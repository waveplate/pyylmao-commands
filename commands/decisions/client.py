"""Reusable typed OpenRouter Decisions client; no dependency on commands.gpt."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import json
import math
from pathlib import Path
from threading import Lock

import aiohttp
import llm

from pyylmao.config import BASE_DIR
from pyylmao.kv.backends.sqlite import KvContext
from pyylmao.llm_usage import (
    begin_scope,
    end_scope,
    ensure_budget_available,
    record_auxiliary_usage,
)

DECISIONS_URL = "https://openrouter.ai/api/alpha/decisions"
DEFAULT_DECISION_MODEL = "typesafe/jev-1.13-20260917"
DEFAULT_DECISION_TIMEOUT = 10
_request_log_lock = Lock()


def _log_request(request, cfg):
    filename = cfg.get("request_log", default="").expect()
    if not filename:
        return
    path = Path(filename)
    if not path.is_absolute():
        path = BASE_DIR / path
    with _request_log_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as output:
            output.write(
                json.dumps(request, ensure_ascii=False, allow_nan=False) + "\n"
            )


def _number(value, minimum=0, maximum=float("inf")):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and minimum <= value <= maximum
    )


def _validate_questions(questions):
    if not isinstance(questions, dict) or not questions:
        raise ValueError("questions must be a non-empty map of named questions")
    for name, spec in questions.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(spec, dict):
            raise ValueError("Each question needs a name and specification")
        kind = spec.get("type")
        if kind not in ("noul", "choice", "score", "box"):
            raise ValueError(f"{name}: type must be noul, choice, score, or box")
        if (
            not isinstance(spec.get("instructions"), str)
            or not spec["instructions"].strip()
        ):
            raise ValueError(f"{name}: instructions must be non-empty text")
        criteria = spec.get("criteria")
        if kind == "score":
            if (
                not isinstance(criteria, list)
                or len(criteria) < 2
                or not all(isinstance(v, str) and v.strip() for v in criteria)
            ):
                raise ValueError(
                    f"{name}: score criteria must contain at least two ordered descriptions"
                )
        elif kind == "choice" or (kind == "noul" and criteria is not None):
            if (
                not isinstance(criteria, dict)
                or len(criteria) < 2
                or not all(
                    isinstance(k, str)
                    and k.strip()
                    and isinstance(v, str)
                    and v.strip()
                    for k, v in criteria.items()
                )
            ):
                raise ValueError(
                    f"{name}: criteria must map option names to descriptions"
                )
            if kind == "noul" and set(criteria) != {"true", "false"}:
                raise ValueError(f"{name}: noul criteria must define true and false")


def _validate_answers(response, questions):
    if not isinstance(response, dict) or not isinstance(response.get("model"), str):
        raise ValueError("Decisions response has no model")
    answers = response.get("answers")
    if not isinstance(answers, dict) or set(answers) != set(questions):
        raise ValueError("Decisions response does not match the requested questions")
    for name, spec in questions.items():
        answer = answers[name]
        if not isinstance(answer, dict):
            raise ValueError(f"{name}: invalid decision answer")
        kind = answer.get("type")
        if kind == "refusal":
            continue
        if kind != spec["type"]:
            raise ValueError(f"{name}: unexpected decision type")
        if "confidence" in answer and not _number(answer["confidence"], 0, 1):
            raise ValueError(f"{name}: invalid confidence")
        if kind == "noul" and not _number(answer.get("noul"), 0, 1):
            raise ValueError(f"{name}: invalid probability")
        if kind == "choice" and answer.get("choice") not in spec["criteria"]:
            raise ValueError(f"{name}: choice is not one of the requested options")
        if kind == "score" and not _number(
            answer.get("score"), 0, len(spec["criteria"]) - 1
        ):
            raise ValueError(f"{name}: score is outside the requested scale")
        if kind in ("choice", "score") and "probabilities" in answer:
            probabilities = answer["probabilities"]
            labels = (
                set(spec["criteria"])
                if kind == "choice"
                else {str(i) for i in range(len(spec["criteria"]))}
            )
            if (
                not isinstance(probabilities, dict)
                or set(probabilities) != labels
                or not all(_number(v, 0, 1) for v in probabilities.values())
                or not math.isclose(sum(probabilities.values()), 1, abs_tol=0.001)
            ):
                raise ValueError(f"{name}: invalid probability distribution")
        if kind == "box":
            box = answer.get("box")
            if (
                not isinstance(box, dict)
                or set(box) != {"top", "bottom", "left", "right"}
                or not all(_number(v, 0, 1) for v in box.values())
                or box["top"] > box["bottom"]
                or box["left"] > box["right"]
            ):
                raise ValueError(f"{name}: invalid bounding box")


async def request_decisions(state, questions, *, model=None, usage_kind="decision"):
    """Return validated typed answers; log a billed response even if its answers are invalid."""
    cfg = KvContext("commands.decisions")
    model = (
        model
        if model is not None
        else cfg.get("model", default=DEFAULT_DECISION_MODEL).expect()
    )
    timeout = cfg.get("timeout", default=DEFAULT_DECISION_TIMEOUT).expect()
    if not isinstance(model, str) or not model.strip():
        raise ValueError("Decision model must be a non-empty OpenRouter model ID")
    if not _number(timeout):
        raise ValueError("Decision timeout must be a non-negative number of seconds")
    if not isinstance(state, (str, list, dict)) or (
        isinstance(state, str) and not state.strip()
    ):
        raise ValueError("state must contain text, an object, or media parts")
    _validate_questions(questions)
    max_questions = cfg.get("max_questions", default=100).expect(int)
    max_bytes = cfg.get("max_request_bytes", default=256000).expect(int)
    request = {"model": model, "state": state, "questions": questions}
    if max_questions <= 0 or len(questions) > max_questions:
        raise ValueError(f"Decisions request exceeds max_questions ({max_questions})")
    if (
        max_bytes <= 0
        or len(json.dumps(request, allow_nan=False).encode("utf-8")) > max_bytes
    ):
        raise ValueError(f"Decisions request exceeds max_request_bytes ({max_bytes})")
    ensure_budget_available()
    key = llm.get_key(key_alias="openrouter", env_var="OPENROUTER_KEY") or llm.get_key(
        key_alias="openrouter", env_var="OPENROUTER_API_KEY"
    )
    if not key:
        raise ValueError("No OpenRouter API key configured")
    token = begin_scope(usage_kind)
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=timeout or None)
        ) as session:
            _log_request(request, cfg)
            async with session.post(
                DECISIONS_URL, json=request, headers={"Authorization": f"Bearer {key}"}
            ) as result:
                result.raise_for_status()
                response = await result.json()
        usage = response.get("usage", {}) if isinstance(response, dict) else {}
        usage = usage if isinstance(usage, dict) else {}
        cost = usage.get("cost")
        valid_cost = _number(cost)
        input_tokens, output_tokens = usage.get("input_tokens"), usage.get(
            "output_tokens"
        )
        details = usage.get("input_tokens_details") or {}
        cached = details.get("cached_tokens", 0) if isinstance(details, dict) else 0
        resolved_model = response.get("model") if isinstance(response, dict) else None
        response_id = response.get("id") if isinstance(response, dict) else None
        record_auxiliary_usage(
            {
                "response_id": response_id if isinstance(response_id, str) else None,
                "model_id": (
                    resolved_model if isinstance(resolved_model, str) else model
                ),
                "total_input_tokens": input_tokens,
                "total_output_tokens": output_tokens,
                "cache_hit_input_tokens": cached,
                "cache_miss_input_tokens": (
                    max(input_tokens - cached, 0)
                    if _number(input_tokens) and _number(cached)
                    else None
                ),
                "calculated_token_cost": cost if valid_cost else None,
                "calculated_total_cost": cost if valid_cost else None,
                "total_input_cost": cost if valid_cost else None,
                "total_output_cost": 0,
                "billing_status": "complete" if valid_cost else "usage_unavailable",
                "type": "decisions_api",
                "usage_kind": usage_kind,
            }
        )
        _validate_answers(response, questions)
        return response
    finally:
        end_scope(token)


def request_decisions_sync(*args, **kwargs):
    """Work in sync tools even when their caller already runs an asyncio loop."""

    def run():
        return asyncio.run(request_decisions(*args, **kwargs))

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return run()
    context = copy_context()
    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(context.run, run).result()
