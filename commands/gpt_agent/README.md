# Subagents

`spawn_agent` completes a focused task in a fresh conversation. By default it
uses the invoking GPT model, including its routing suffix. The subagent receives
the supplied task, context, a dedicated system prompt, and explicitly named
tools. The tool waits for completion and returns text with usage totals.
GPT batches consecutive `spawn_agent` calls from one response using
`commands.gpt_agent.max_simultaneous` and returns their results in call order.

Registered tools:

- `list_agent_models()` lists configured overrides and descriptions.
- `spawn_agent(task, model="", context="", tool_names=None)` completes a task.
  Omit `model` to reuse the invoking model. An explicit name or ID must be in
  `commands.gpt_agent.models`. Omit `tool_names` for a text-only task.
  For a price lookup, pass `tool_names=["semantic_search"]` to find sources
  or `["fetch_url_contents"]` to open a known URL.

`gpt_agent` is a tool-only module loaded through `config.json`'s `enabled` list.
`AgentTools` has no chat pattern or entrypoint. The LLM uses `list_agent_models`
to inspect its choices and `spawn_agent` to delegate a task.

Its `_kv_initial.json`
seeds `commands.gpt_agent` when loaded, preserving existing values. Initial
choices are `small` (`openrouter/openai/gpt-oss-20b:floor`) and `fast`
(`openrouter/deepseek/deepseek-v4-flash:floor`). Edit the KV map to change them:

```json
{
  "default_model": "small",
  "models": {
    "small": {
      "model": "openrouter/openai/gpt-oss-20b:floor",
      "description": "Extraction, summaries, and rewriting",
      "options": {"reasoning_effort": "low"}
    },
    "coding": {
      "model": "openrouter/deepseek/deepseek-v4-flash:floor",
      "description": "Focused coding tasks"
    }
  }
}
```

`models` also accepts a list of exact IDs or names mapped directly to IDs.
Configured options apply when choosing a model from this list. Calls without an
invoking model use `default_model` or the first configured choice if it is absent.

| `commands.gpt_agent` key | Default | Meaning |
| --- | --- | --- |
| `default_model` | `small` | Fallback when there is no invoking model. |
| `allowed_tools` | `null` | Optional list restricting tools available to subagents. |
| `max_simultaneous` | `4` | Concurrent subagents per GPT invocation, clamped to 1–8. |
| `max_tokens` | `2048` | Default output allowance per model request. |
| `max_input` | `32768` | Cumulative input-token limit per task. |
| `max_completion` | `8192` | Cumulative output-token limit per task. |
| `max_spend` | `0.25` | Cumulative spend limit per task, in dollars. |
| `max_chain` | `8` | Maximum model requests per task. |
| `max_request_bytes` | `128000` | Maximum supplied task and context size. |
| `max_output_bytes` | `64000` | Maximum returned text and cumulative tool-output size. |
| `system` | Focused-task instructions | Optional subagent system prompt. |

Each batch splits the parent's remaining output-token allowance across its
subagents. Input and spend are checked between measured requests. Requests
already in flight may cross an input or spend limit. Selected tools retain the
caller's ACL identity and are checked again before use. Subagents cannot spawn
other subagents or enable more tools. Discovery tools are not added to their context.

Every completed request, including tool-only turns, enters `logs.gpt._billing`
immediately. Entries include the provider request ID when supplied, requested
model, served model when reported, tier, `usage_kind`, `invocation_id`,
`parent_invocation_id`, and `root_invocation_id`. Descendant usage contributes to
the parent's limits and final billing summary. Summaries do not duplicate entries.

Reported costs take precedence over token-price estimates. The existing 5%
inference surcharge is preserved; decisions retain their exact reported cost.
`billing_status` distinguishes `complete`, `estimated`, and `usage_unavailable`.
A failed request without usage is recorded with an unknown cost. Unavailable
usage is excluded from token and spend totals.

Other commands can use `commands.llm_usage.begin_scope` / `end_scope` in a
`try` / `finally` to correlate their decision and delegated calls.
