# Decision models

This tool-only module and its reusable client are independent of GPT. They use
[OpenRouter's Decisions API](https://openrouter.ai/docs/guides/features/decisions)
for typed judgments without requesting a conversational answer.

The `make_decisions(state, questions, model="")` LLM tool returns readable
answers, probabilities, and usage. `state` accepts text, an object, or a list of
text and media parts. Each named question has `type`, `instructions`, and any
required `criteria`:

- `noul`: yes/no probability; optionally define `true` and `false` criteria.
- `choice`: a choice from a map of option names to descriptions.
- `score`: a position on a list of ordered descriptions, indexed from zero.
- `box`: image-localization coordinates on models supporting this primitive.

Example `questions`:

```json
{
  "payment_issue": {
    "type": "noul",
    "instructions": "Does the ticket describe a payment issue?"
  },
  "team": {
    "type": "choice",
    "instructions": "Which team should handle the ticket?",
    "criteria": {"billing": "Payments and invoices", "support": "Other issues"}
  },
  "urgency": {
    "type": "score",
    "instructions": "How urgent is the issue?",
    "criteria": ["Minor inconvenience", "Work is blocked", "Account unavailable"]
  }
}
```

The `decisions` module exposes `make_decisions` to the LLM and has no chat
pattern or entrypoint.

Reusable Python API:

```python
from pyylmao.commands.decisions.client import request_decisions, request_decisions_sync

result = await request_decisions(state, questions)
probability = result["answers"]["payment_issue"]["noul"]
```

`request_decisions_sync` works in synchronous callers, including tools running
inside an existing asyncio loop. Check each answer's type: provider refusals use
`type: "refusal"` and display as “Not answered”. Malformed or missing answers
raise validation errors. Billed responses are logged before answer validation.

| KV key | Default |
| --- | --- |
| `commands.decisions.model` | `typesafe/jev-1.13-20260917` |
| `commands.decisions.timeout` | `10` seconds; `0` disables the timeout |
| `commands.decisions.max_questions` | `100` |
| `commands.decisions.max_request_bytes` | `256000` |
| `commands.decisions.request_log` | Empty, so request logging is off |

Set `request_log` to a path such as `logs/decisions_requests.jsonl` to record
the model, state, and questions immediately before each HTTP request. Each
request, including a tool-selection batch, is recorded on its own line.
Relative paths resolve under `PYYLMAO_HOME`.

The client owns HTTP timeout configuration and reads `commands.decisions.timeout`
on each request. Callers do not supply a timeout. Both Python callers and the LLM
tool can override the decision model. API keys use the existing `llm` `openrouter`
alias, `OPENROUTER_KEY`, then `OPENROUTER_API_KEY`.

Actual `usage.cost`, tokens, request ID, model, and invocation relationships enter
`logs.gpt._billing`. Calls from GPT or a subagent contribute to all enclosing
invocation limits. Missing or invalid cost is recorded as `usage_unavailable` and
displayed as unavailable. Those entries are ignored by quota and invocation
limits; valid decision answers are still returned.

GPT's automatic tool selection uses this client. Its existing
`commands.gpt.tools.decision_model` and `decision_threshold` keys control tool
selection policy. All decision requests use this client's timeout setting above.
