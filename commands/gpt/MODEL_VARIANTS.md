# OpenRouter model variants and service tiers

Use routing suffixes directly in GPT commands, with or without the `openrouter/`
prefix, or append them to an existing OpenRouter alias:

```text
@openai/gpt-6.1-terra:floor hello
@@openrouter/openai/gpt-6.1-terra:nitro hello
@terra:floor hello
@openai/gpt-6.1-terra service_tier=flex hello
```

Routing variants (`:floor`, `:nitro`, `:exacto`, and the deprecated `:online`)
use the catalog model's capabilities, pricing metadata, and default settings.
The suffix stays in the model name sent to OpenRouter. Catalog variants such as
`:free` keep their own metadata and may be combined with routing variants.
An alias can also point directly to a model name containing routing variants.

`:floor` admits flex endpoints and sorts by price; `:nitro` admits priority
endpoints and sorts by throughput. They can still use standard endpoints.
Use `service_tier=flex`, `service_tier=priority` (or `fast`),
`service_tier=ultrafast`, or `service_tier=default` to select a tier explicitly.
Availability and fallback behavior depend on OpenRouter and the model.

Billing summaries, billing logs, and invocation spend limits use the cost
OpenRouter reports for each response. This accounts for discounts, higher tier
rates, and fallbacks without assuming a fixed price multiplier. The existing
5% surcharge is applied to that cost. When a response does not report a valid
cost, billing falls back to catalog or configured token prices. The pre-request
price-per-million-token guard also uses catalog or configured prices.

See OpenRouter's [model variant documentation](https://openrouter.ai/docs/guides/routing/model-variants/overview)
and [service tier documentation](https://openrouter.ai/docs/guides/features/service-tiers).
