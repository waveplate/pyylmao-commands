"""Invocation budgets, usage accounting, and IRC billing summaries."""

import logging
import math
import time
from math import isinf
from typing import Any, Dict, Optional

from art import text2art
from flatten_dict import flatten
from llm import Response
from pyylmao.kv.backends.sqlite import KvContext
from pyylmao.llm_usage import current_scope, log_billing_entry

from .common import PyyModelPrice, _proc_elapsed

kv = KvContext("logs.gpt")
logger = logging.getLogger(__name__)


def _current_irc_msg_id(explicit=None):
    if explicit:
        return explicit
    scope = current_scope()
    return scope.event.msg_id if scope and scope.event else None


def has_pricing(pricing: Optional[PyyModelPrice]) -> bool:
    _proc_elapsed("billing.has_pricing()")
    if pricing is None:
        return False
    return any(
        0 < getattr(pricing, attr) < math.inf
        for attr in ("input_mtok", "output_mtok", "cache_read_mtok")
    )


def _per_token_rate(pricing: PyyModelPrice, attr: str) -> float:
    value = getattr(pricing, attr)
    return 0.0 if isinf(value) else value / 1000000.0


def _reported_cost(usage: dict, name: str) -> Optional[float]:
    for prefix in ("api_usage.", "details.", ""):
        value = usage.get(prefix + name)
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and value >= 0
        ):
            return float(value)
    return None


def _response_usage_data(response: Response) -> dict:
    data = dict(response.usage().__dict__)
    payload = getattr(response, "response_json", None)
    if isinstance(payload, dict):
        payload = payload.get("response", payload)
        if isinstance(payload, dict):
            if isinstance(payload.get("id"), str):
                data["provider_response_id"] = payload["id"]
            if isinstance(payload.get("model"), str):
                data["served_model"] = payload["model"]
            if isinstance(payload.get("usage"), dict):
                data["api_usage"] = payload["usage"]
            if payload.get("service_tier") is not None:
                data["service_tier"] = payload["service_tier"]
    return data


def _calculate_billing(
    pricing: PyyModelPrice, usage: dict, log=False, irc_msg_id=None
) -> Dict[str, Any]:
    _proc_elapsed("billing._calculate_billing()")
    if not usage:
        raise ValueError("Usage dict is empty")
    usage = flatten(usage, reducer="dot")
    output = usage.get("completion_tokens") or usage.get("output") or 0
    input_ = usage.get("prompt_tokens") or usage.get("input") or 0
    cached = (
        usage.get("prompt_tokens_details.cached_tokens")
        or usage.get("details.input_tokens_details.cached_tokens")
        or usage.get("details.prompt_tokens_details.cached_tokens")
        or 0
    )
    uncached = max(input_ - cached, 0)
    input_cost = uncached * _per_token_rate(pricing, "input_mtok")
    cache_rate = _per_token_rate(pricing, "cache_read_mtok")
    if isinf(pricing.cache_read_mtok):
        cache_rate = _per_token_rate(pricing, "input_mtok")
    cached_cost = cached * cache_rate
    output_cost = output * _per_token_rate(pricing, "output_mtok")
    token_cost = input_cost + cached_cost + output_cost
    reported_cost = _reported_cost(usage, "cost")
    if reported_cost is not None:
        reported_input = _reported_cost(
            usage, "cost_details.upstream_inference_input_cost"
        )
        reported_output = _reported_cost(
            usage, "cost_details.upstream_inference_output_cost"
        )
        if (
            reported_input is not None
            and reported_output is not None
            and reported_input + reported_output > 0
        ):
            scale = reported_cost / (reported_input + reported_output)
            cache_share = (
                cached_cost / (input_cost + cached_cost)
                if input_cost + cached_cost > 0
                else 0.0
            )
            cached_cost = reported_input * scale * cache_share
            input_cost = reported_input * scale - cached_cost
            output_cost = reported_output * scale
        elif token_cost > 0:
            scale = reported_cost / token_cost
            input_cost, cached_cost, output_cost = (
                input_cost * scale,
                cached_cost * scale,
                output_cost * scale,
            )
        else:
            input_cost, cached_cost, output_cost = reported_cost, 0.0, 0.0
        token_cost = reported_cost
    result = {
        "total_input_tokens": float(input_),
        "total_output_tokens": float(output),
        "cache_hit_input_tokens": float(cached),
        "cache_miss_input_tokens": float(uncached),
        "total_input_cost": input_cost + cached_cost,
        "total_output_cost": output_cost,
        "cache_hit_input_cost": cached_cost,
        "cache_miss_input_cost": input_cost,
        "calculated_token_cost": token_cost,
        "calculated_total_cost": token_cost * 1.05,
        "service_tier": usage.get("service_tier"),
        "billing_status": "complete" if reported_cost is not None else "estimated",
        "served_model": usage.get("served_model"),
        "_raw": {"pricing": pricing, "usage": usage},
    }
    if log:
        try:
            resolved = (
                irc_msg_id
                or usage.get("irc_msg_id")
                or usage.get("message_id")
                or usage.get("msg_id")
                or _current_irc_msg_id()
            )
            entry = result.copy()
            entry.update(
                response_id=usage.get("response_id"),
                model_id=usage.get("model_id"),
                irc_msg_id=resolved,
                msg_id=resolved,
                message_id=resolved,
            )
            log_billing_entry(entry)
        except Exception as e:
            logger.error(f"Error logging billing entry: {e}")
            raise RuntimeError("Failed to log LLM usage") from e
    return result


def _effective_invocation_limit(
    name: str, configured: Any, requested: Any = None
) -> int | float:
    integer = name != "max_spend"

    def checked(value: Any) -> int | float:
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
            or (integer and not float(value).is_integer())
        ):
            raise ValueError(
                f"{name} must be a non-negative {'integer' if integer else 'number'}"
            )
        return int(value) if integer else float(value)

    configured = checked(configured)
    if requested is None:
        return configured
    requested = checked(requested)
    if not configured:
        return requested
    return min(configured, requested) if requested else configured


class InvocationBudget:
    def __init__(self, pricing: PyyModelPrice, configured: dict, requested: dict):
        self.pricing = pricing
        self.default_max_tokens = _effective_invocation_limit(
            "max_tokens", configured.get("max_tokens", 8192)
        )
        if not self.default_max_tokens:
            raise ValueError("max_tokens must be a positive integer")
        self.max_input = _effective_invocation_limit(
            "max_input", configured.get("max_input", 0), requested.get("max_input")
        )
        self.max_completion = _effective_invocation_limit(
            "max_completion",
            configured.get("max_completion", 0),
            requested.get("max_completion"),
        )
        self.max_spend = _effective_invocation_limit(
            "max_spend", configured.get("max_spend", 0), requested.get("max_spend")
        )
        self.input_tokens = 0
        self.completion_tokens = 0
        self.spend = 0.0
        self.usage_unavailable = False
        self._requested_max_tokens = None

    def cap_completion(self, options: dict, *, model=None) -> None:
        fields = getattr(getattr(model, "Options", None), "model_fields", None)
        key = "max_tokens"
        if fields is not None and key not in fields:
            key = next(
                (
                    name
                    for name in ("max_output_tokens", "num_predict")
                    if name in fields
                ),
                None,
            )
            if key is None:
                return
        if options.get(key) is None:
            provider_default = getattr(model, "default_max_tokens", None)
            if (
                isinstance(provider_default, int)
                and not isinstance(provider_default, bool)
                and provider_default > 0
            ):
                options[key] = min(self.default_max_tokens, provider_default)
            else:
                options[key] = self.default_max_tokens
        if not self.max_completion:
            return
        remaining = self.max_completion - self.completion_tokens
        if remaining <= 0:
            return
        if self._requested_max_tokens is None:
            requested = options.get(key)
            if (
                isinstance(requested, int)
                and not isinstance(requested, bool)
                and requested > 0
            ):
                self._requested_max_tokens = requested
        options[key] = min(remaining, self._requested_max_tokens or remaining)

    def record(
        self, response: Response, *, log=False, irc_msg_id=None
    ) -> Optional[str]:
        usage = response.usage()
        input_tokens, output_tokens = usage.input, usage.output
        valid = [
            isinstance(value, int) and not isinstance(value, bool) and value >= 0
            for value in (input_tokens, output_tokens)
        ]
        resolved = irc_msg_id or _current_irc_msg_id()
        usage_data = (
            extract_usages(response, irc_msg_id=resolved)
            if log
            else _response_usage_data(response)
        )
        for key, ok in zip(("input", "output"), valid):
            if not ok:
                usage_data[key] = 0
        cost = _calculate_billing(self.pricing, usage_data, log=False)
        for key, ok in zip(("total_input_tokens", "total_output_tokens"), valid):
            if not ok:
                cost[key] = None
        if not all(valid) and cost["billing_status"] == "estimated":
            cost.update(
                calculated_token_cost=None,
                calculated_total_cost=None,
                billing_status="usage_unavailable",
            )
        if log:
            entry = dict(
                cost,
                response_id=usage_data.get("response_id"),
                model_id=usage_data.get("model_id"),
                irc_msg_id=resolved,
                msg_id=resolved,
                message_id=resolved,
            )
            log_billing_entry(entry)
        return self.record_external(cost)

    def record_external(self, entry: dict) -> Optional[str]:
        if entry.get("billing_status") == "usage_unavailable":
            return self.limit_reason()
        for name, attr in (
            ("total_input_tokens", "input_tokens"),
            ("total_output_tokens", "completion_tokens"),
        ):
            value = entry.get(name)
            if (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(value)
                and value >= 0
                and float(value).is_integer()
            ):
                setattr(self, attr, getattr(self, attr) + int(value))
            elif self.max_input or self.max_completion:
                self.usage_unavailable = True
        cost = entry.get("calculated_total_cost")
        if (
            isinstance(cost, (int, float))
            and not isinstance(cost, bool)
            and math.isfinite(cost)
            and cost >= 0
        ):
            self.spend += cost
        elif self.max_spend:
            self.usage_unavailable = True
        return self.limit_reason()

    def limit_reason(self) -> Optional[str]:
        if self.usage_unavailable:
            return "usage unavailable; cannot enforce invocation limits"
        if self.max_input and self.input_tokens >= self.max_input:
            return (
                f"max_input {self.max_input} reached ({self.input_tokens} input tokens)"
            )
        if self.max_completion and self.completion_tokens >= self.max_completion:
            return f"max_completion {self.max_completion} reached ({self.completion_tokens} completion tokens)"
        if self.max_spend and self.spend >= self.max_spend:
            return (
                f"max_spend ${self.max_spend:.6f} reached (${self.spend:.6f} estimated)"
            )
        return None


def budget_text(budget: InvocationBudget) -> str:
    """Describe remaining invocation resources to the model."""
    used = (budget.input_tokens, budget.completion_tokens, budget.spend)
    limits = (budget.max_input, budget.max_completion, budget.max_spend)
    input_pct, output_pct, spend_pct = [
        value / limit * 100 if limit else 0.0 for value, limit in zip(used, limits)
    ]
    peak = max(input_pct, output_pct, spend_pct)
    if peak >= 70:
        urgency = "CRITICAL: over 70% used - FINISH NOW, no new tool calls, give final answer immediately."
    elif peak >= 50:
        urgency = "WARNING: over 50% used - hurry up, wrap up, avoid extra tool calls."
    elif peak >= 40:
        urgency = "Over 40% used - be concise, hurry up."
    else:
        urgency = "Keep answers tight so you do not hit limits."
    spend_limit = f"${budget.max_spend:.4f}" if budget.max_spend else "inf"
    return (
        f"[Token budget: input {budget.input_tokens}/{budget.max_input or 'inf'} ({input_pct:.1f}%) | "
        f"completion {budget.completion_tokens}/{budget.max_completion or 'inf'} ({output_pct:.1f}%) | "
        f"spend ${budget.spend:.4f}/{spend_limit} ({spend_pct:.1f}%) | "
        f"max per reply ~{budget.default_max_tokens} tokens. {urgency}]"
    )


def _compile_billing(
    pricing: PyyModelPrice, usage_data: list[Dict[str, Any]], irc_msg_id=None
) -> Dict[str, Any]:
    _proc_elapsed(f"billing._compile_billing() for {len(usage_data)} usage records")
    if pricing is None:
        raise ValueError("Pricing information is required")
    keys = (
        "total_input_tokens",
        "total_output_tokens",
        "cache_hit_input_tokens",
        "cache_miss_input_tokens",
        "total_input_cost",
        "total_output_cost",
        "cache_hit_input_cost",
        "cache_miss_input_cost",
        "calculated_token_cost",
        "calculated_total_cost",
    )
    totals = {k: 0.0 for k in keys}
    resolved = irc_msg_id or _current_irc_msg_id()
    for usage in usage_data:
        data = _calculate_billing(pricing, usage, log=True, irc_msg_id=resolved) or {}
        for key in keys:
            value = data.get(key)
            if isinstance(value, (int, float)):
                totals[key] += float(value)
    return totals


def _total_spent_by_period(
    start: float, end: float, fields: list[str] = ["calculated_total_cost"]
) -> dict:
    _proc_elapsed("billing._total_spent_by_period()")
    totals = {f: 0.0 for f in fields}
    try:
        for row in kv.get("_billing", default=[]).expect(list):
            created = row.get("created")
            if not isinstance(created, (int, float)) or not start <= created <= end:
                continue
            for field in fields:
                value = row.get(field)
                if not isinstance(value, (int, float)):
                    logger.warning(
                        f"Billing entry field '{field}' is not a number: {value} ({type(value)})"
                    )
                    continue
                totals[field] += float(value)
    except Exception as e:
        logger.error(f"Error summing billing by period: {e}")
        raise
    _proc_elapsed("billing._total_spent_by_period() done")
    return totals


def _total_spent_last_hrs(hours: int = 24) -> float:
    _proc_elapsed("billing._total_spent_last_hrs()")
    now = int(time.time())
    total = _total_spent_by_period(now - hours * 3600, now).get("calculated_total_cost")
    if isinstance(total, (int, float)):
        return float(total)
    raise ValueError(
        f"'calculated_total_cost' is not a number: {total} ({type(total)})"
    )


def get_mtok_price_limits() -> tuple[float, float]:
    limits = KvContext("commands.gpt").get("limits.mtok_price", default={}).expect(dict)
    input_limit = limits.get("input", 1.0)
    completion_limit = limits.get("completion", 2.0)
    return (
        input_limit if input_limit > 0 else math.inf,
        completion_limit if completion_limit > 0 else math.inf,
    )


def check_mtok_price_limit(model) -> tuple[bool, str]:
    max_input, max_completion = get_mtok_price_limits()
    input_price = model.pricing.input_mtok
    output_price = model.pricing.output_mtok
    if input_price > max_input:
        return (
            False,
            f"Model input price (${input_price:.4f}/mtok) exceeds limit (${max_input:.4f}/mtok)",
        )
    if output_price > max_completion:
        return (
            False,
            f"Model completion price (${output_price:.4f}/mtok) exceeds limit (${max_completion:.4f}/mtok)",
        )
    return True, ""


def get_show_billing_threshold() -> float:
    value = KvContext("commands.gpt").get("show_billing", default=0.0).expect()
    return max(0.0, value or 0.0)


def sigfloat(x: float, decimals: int = 2) -> str:
    if x == 0:
        return "0"
    s = f"{x:.{decimals}f}"
    if float(s) == 0:
        exp = math.floor(math.log10(abs(x)))
        s = f"{round(x, -exp):.{max(0, -exp)}f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def extract_usages(response: Response, irc_msg_id=None) -> Dict[str, Any]:
    _proc_elapsed("billing.extract_usages()")
    usage_dict = _response_usage_data(response)
    usage_dict["response_id"] = usage_dict.get("provider_response_id") or getattr(
        response, "id", None
    )
    usage_dict["model_id"] = getattr(getattr(response, "model", None), "model_id", None)
    resolved = irc_msg_id or _current_irc_msg_id()
    if resolved:
        usage_dict["irc_msg_id"] = resolved
        usage_dict["msg_id"] = resolved
        usage_dict["message_id"] = resolved
    return usage_dict


def _explicit_reasoning_option(responses: list[Response], supplied: Any) -> Any:
    for response in responses:
        options = dict(response.prompt.options)
        if options.get("reasoning_enabled") is False:
            return False
        if options.get("reasoning_effort") is not None:
            return options["reasoning_effort"]
    return supplied


def _accessible_tool_count(responses: list[Response]) -> int:
    return max((len(response.prompt.tools) for response in responses), default=0)


def print_billing_summary(
    model,
    responses: list[Response],
    hyperparams: Any = None,
    gpt_elapsed: float = 0.0,
    output_fn=None,
    irc_msg_id=None,
) -> str:
    _proc_elapsed("billing.print_billing_summary() start")
    reasoning_effort = (hyperparams or {}).get("reasoning_effort", None)
    reasoning_effort = _explicit_reasoning_option(responses, reasoning_effort)
    num_tools = _accessible_tool_count(responses)
    resolved = irc_msg_id or _current_irc_msg_id()
    totals = (
        _compile_billing(
            model.pricing,
            [extract_usages(r, irc_msg_id=resolved) for r in responses],
            irc_msg_id=resolved,
        )
        or {}
    )
    scope = current_scope()
    auxiliary = scope.entries if scope else []
    decision_totals = {key: 0.0 for key in totals}
    has_decisions = False
    for entry in auxiliary:
        is_decision = entry.get("type") == "decisions_api" or entry.get(
            "usage_kind"
        ) in ("decision", "tool_selection")
        has_decisions = has_decisions or is_decision
        target = decision_totals if is_decision else totals
        for key in target:
            value = entry.get(key)
            if (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(value)
            ):
                if target[key] is not None:
                    target[key] += value
            elif key in (
                "total_input_tokens",
                "total_output_tokens",
                "calculated_total_cost",
            ):
                target[key] = None
    threshold = get_show_billing_threshold()
    main_cost = totals["calculated_total_cost"]
    decision_cost = decision_totals["calculated_total_cost"]
    if (
        threshold > 0
        and main_cost is not None
        and decision_cost is not None
        and main_cost + decision_cost <= threshold
    ):
        return ""

    def usage_text(key, formatter):
        def formatted(value):
            return "?" if value is None else formatter(value)

        text = formatted(totals.get(key, 0.0))
        if has_decisions:
            text += "+" + formatted(decision_totals.get(key, 0.0))
        return text

    savings = totals.get("cache_hit_input_cost", 0.0) + decision_totals.get(
        "cache_hit_input_cost", 0.0
    )
    last_24h_txt = ""
    try:
        value = _total_spent_last_hrs(24)
        if isinstance(value, (int, float)):
            last_24h_txt = sigfloat(value * 100)
    except Exception as e:
        logger.error(f"error fetching last 24h spend: {e}")
    GLYPH_REQ = " \u2753\ufe0e "
    GLYPH_SEC = " \u00a7 "
    GLYPH_CENT = " \u00a2 "
    GLYPH_IN = " \U0001f886 "
    GLYPH_OUT = " \U0001f885 "
    GLYPH_CASH = " \u0024 "
    GLYPH_24HR = " \u2211 "
    GLYPH_TOOLS = " \U0001f6e0\ufe0e "
    GLYPH_ROUTER = "\U0001f50c\ufe0e  "
    GLYPH_CELL = "\x02\x0389,93"
    parts = []
    calls = len(responses) + len(auxiliary)
    if calls > 1:
        parts.append(f"\x0394{text2art(str(calls), 'fancy63')} {GLYPH_CELL}{GLYPH_REQ}")
    parts.append(
        f"\x0394{text2art(f'{gpt_elapsed:.1f}', 'fancy63')} {GLYPH_CELL}{GLYPH_SEC}"
    )
    parts.append(
        f"\x0394{text2art(usage_text('total_input_tokens', lambda value: str(int(value))), 'fancy63')} {GLYPH_CELL}{GLYPH_IN}"
    )
    parts.append(
        f"\x0394{text2art(usage_text('total_output_tokens', lambda value: str(int(value))), 'fancy63')} {GLYPH_CELL}{GLYPH_OUT}"
    )
    parts.append(
        f"\x0394{text2art(usage_text('calculated_total_cost', lambda value: sigfloat(value * 100.0)), 'fancy63')} {GLYPH_CELL}{GLYPH_CENT}"
    )
#    if savings is not None and savings > 0.0:
#        parts.append(
#            f"\x0394{text2art(sigfloat(savings*100.0), 'fancy63')}\u00a2 {GLYPH_CELL}{GLYPH_CASH}"
#        )
    if last_24h_txt:
        parts.append(
            f"\x0394{text2art(last_24h_txt.strip(),'fancy63')}\u00a2 {GLYPH_CELL}{GLYPH_24HR}"
        )
    if num_tools > 0:
        parts.append(
            f"\x0394{text2art(str(num_tools), 'fancy63')} {GLYPH_CELL}{GLYPH_TOOLS}"
        )
    if hasattr(model, "model_id") and hasattr(model, "provider"):
        parts.append(
            f"\x0394{text2art(model.model_id,'fancy57')} \x0393{text2art(model.provider,'fancy57')} {GLYPH_CELL}{GLYPH_ROUTER}\x03"
        )
    if reasoning_effort is False:
        parts.append("\x0394 reasoning: \x0304disabled\x03")
    elif reasoning_effort is not None:
        parts.append(f"\x0394 reasoning: \x0300{reasoning_effort}\x03")
    if any(entry.get("billing_status") == "usage_unavailable" for entry in auxiliary):
        parts.append("\x0304 usage cost unavailable\x03")
    summary = "\x0f\x0394,89" + "\x0f \x0394,89".join(parts)
    _proc_elapsed("billing.print_billing_summary() done")
    if output_fn:
        output_fn(summary)
    return summary
