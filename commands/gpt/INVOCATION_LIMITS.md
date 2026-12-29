# GPT request and chain limits

Models that expose an output-token limit get an explicit allowance. This prevents providers
from reserving almost the entire context window for output when no limit is sent,
which can reject a prompt after tool schemas and results are included.

| KV key | Default | Scope |
| --- | --- | --- |
| `commands.gpt.tools.max_tokens` | `8192` | Default output allowance per response, including reasoning tokens. Must be a positive integer. |
| `commands.gpt.tools.max_input` | `262144` | Cumulative input tokens across one invocation. |
| `commands.gpt.tools.max_completion` | `32768` | Cumulative output tokens across one invocation. |
| `commands.gpt.tools.max_spend` | `1.0` | Cumulative spend in USD across the invocation, including decisions and delegated tasks. |
| `commands.gpt.tools.max_bytes` | `256000` | Cumulative tool-output byte limit, enforced before sending results back to the model. |
| `commands.gpt.tools.max_chain` | `32` | Maximum chain responses and tool calls. |

Model options and request parameters can override the per-response allowance,
for example `max_tokens=4096` for OpenRouter models. The remaining cumulative
completion allowance can lower it further. The bot uses the provider's supported
option name, including `max_output_tokens` for Gemini.

Existing KV values remain authoritative. `0` disables a cumulative token or spend
limit; it does not disable the per-response default. Consequently existing stores
with `max_completion=0` still receive the `8192` output allowance without needing
a KV migration. Request-level cumulative limits may tighten configured limits
but cannot raise them.

Input and spend accounting happens after each response, before the next model
or tool call. These cumulative limits do not guarantee that a single request
fits a model's context window; the prompt plus its output allowance must fit.

Automatic tool decisions, explicit decision calls, and all subagent requests
contribute to the parent's cumulative input, output, and spend. Each subagent
also has its own tighter limits under `commands.gpt_agent`. Usage is logged per
provider request and included once in the parent's final summary. See the
[subagent documentation](../gpt_agent/README.md).

The summary separates input tokens, output tokens, and query cost into
`main+decision` values. Main includes subagents; decision includes automatic
tool selection and explicit decisions made by either the main model or a
subagent. Costs retain the footer's cents unit. This display split does not
change the combined limits or the per-request billing ledger.

Entries marked `usage_unavailable` remain in the ledger but are ignored by quota
and invocation accounting. Missing usage does not stop the invocation.
