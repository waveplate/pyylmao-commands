# Automatic tool selection

Before each new GPT invocation whose model supports tools, GPT sends the original
user prompt and eligible names from `commands.gpt.tools.decision_tools` to
[OpenRouter Decisions](https://openrouter.ai/docs/guides/features/decisions).
Each tool gets an independent `noul` question, so several tools can apply to the
same prompt. Tools with probabilities **at or above** the threshold are enabled
for that invocation. Selection does not modify persistent tool state.

The routing catalog is a list of tool names. Descriptions, docstrings, argument
schemas, and examples are excluded from the decision request. Each question is
a compact yes/no evaluation. Selected tools retain their original complete
definitions, which are then supplied to the main model. Use clear, descriptive
tool names so the decision model can identify the capabilities they provide.
Tools do not need descriptions to be considered for routing. The request builder
receives a list of name strings; complete tool objects stay in the local registry.

`decision_tools` is a list of command names and individual tool names, read on
each new invocation. For example, `["search", "make_decisions"]` includes every
tool registered by the `search` command plus the individual `make_decisions` tool.
Command entries include tools registered directly and methods from registered
toolbox classes. You can mix commands and tools; overlapping entries are deduplicated.
If a name identifies both a command and an individual tool, both are included.
An empty or missing list disables automatic selection; it does not fall back to
the entire registry. Unknown names and toolbox classes themselves are skipped. Tools
outside this list can still be enabled explicitly or through tool discovery.

`decision_tools_defaults` uses the same name expansion to enable tools on every
tool-capable request. Default tools pass ACL checks and skip decision scoring.
Use `[]` to start without default tools. The initializer supplies the five
built-in artifact, image, and discovery tools.

`tools.persist_state` is generated runtime data recording recently used tools
and timestamps per user. Recent tools stay enabled for `tools.persist` seconds
(default `300`); set `commands.gpt.tools.persist` to `0` to disable this cache.
It is not another tool configuration list.

The legacy `commands.gpt.tools.state` setting is unused. `@model` and `@@model`
use the same tool setup. To enable a particular tool for one request, use
`tools=semantic_search,fetch_url_contents`; these names are still ACL-checked.
`!tools` lists registered command tools and marks membership in the decision
pool; `!tools enabled` filters that list to decision candidates. Neither command
writes tool state. The decision pool controls automatic selection, while all
registered, authorized tools remain available through discovery.

Pass `showtools=true`, `showtools=True`, or `+showtools` to print the enabled tool
names before the model request, for example `@model showtools=true your prompt`.
`show_tools=true` is also accepted. If no tools are enabled, it prints
`Enabled tools: none`. This option does not enable debug profiling.

Set `debug=true`, `debug=True`, or `+debug` to print the decision model and
threshold, original prompt, expanded candidate tool names, returned probabilities,
and selected tool names. Candidates are shown after ACL checks and removal of
already enabled tools. Debug also prints the final enabled tool names. The same
output is enabled when `debug` is true in the model's configured hyperparameters.
If selection is skipped or fails, debug output says so. These messages are
suppressed when `debug` is false.

Configure these KV keys:

| Key | Default | Meaning |
| --- | --- | --- |
| `commands.gpt.tools.decision_tools` | `[]` | Command names or individual tool names to consider. Empty skips the decision API. |
| `commands.gpt.tools.decision_tools_defaults` | `["save_artifact", "read_artifact", "view_image", "list_available_tools", "enable_tools"]` | Command names or individual tools to include directly. |
| `commands.gpt.tools.decision_model` | `typesafe/jev-1.13-20260917` | OpenRouter decision model ID; use a pinned version. |
| `commands.gpt.tools.decision_threshold` | `0.5` | Minimum probability, from 0 to 1 inclusive. |
| `commands.gpt.tools.persist` | `300` | Seconds to retain recently used tools per user. `0` disables the cache. |

HTTP timeouts belong to the Decisions client: `commands.decisions.timeout`
controls its requests, including automatic tool selection. The default is
`10` seconds; `0` disables the timeout. GPT does not pass a timeout override.
The former `commands.gpt.tools.decision_timeout` setting is no longer used.

The request uses the `openrouter` key stored by `llm`, or `OPENROUTER_KEY`,
then `OPENROUTER_API_KEY`. Requests use the reusable
[`commands.decisions` client](../decisions/README.md), which uses the existing
`aiohttp` dependency. The LLM-facing `make_decisions` tool also uses it.

ACL-denied, already enabled, duplicate, and unnamed tools are omitted from
the candidate list. Explicitly selected tools and configured default tools remain enabled.
If the API fails or returns invalid answers, GPT logs the failure and continues
with those tools; the main model can still discover and enable other tools.

Logs include the resolved decision model, probabilities, threshold, and selected
names. Reported decision costs enter the GPT spend ledger and contribute to the
invocation's limits and billing summary. The default
threshold is a starting point: review representative prompts, including negated
and unrelated requests, before tuning it, and repeat when changing models.

For this names-only catalog, independent `noul` questions are the recommended
starting point: a prompt can need several tools or none. Ask whether each tool
helps carry out the requested work, excluding mere mentions and explicitly
unwanted capabilities. A single `choice` question suits mutually exclusive
routes; it would force a single answer for a task that needs several tools.

Tune the threshold against labeled examples of real prompts and expected tools,
including multi-tool tasks and prompts that need no tools. Measure missed tools,
unnecessary tools, selection latency, and total invocation cost. Keep discovery
available so the main model can recover from a missed selection. Names-only
routing cannot reliably distinguish tools with opaque or overlapping names;
prefer clearer names. If names alone remain insufficient, the next experiment
would be to allow short capability summaries in the routing catalog. Full schemas
belong with the selected tools sent to the main model.

The command entry point lives in `__init__.py`. `invocation.py` handles request
setup and cleanup, `chain.py` streams replies and runs tools, `injection.py`
queues follow-up messages, and `tools.py` manages tool setup and persistence.
