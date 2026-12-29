import llm

from functools import cache
import os
import json
import requests
import pickle
from cachetools import cached, TTLCache
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, Any, List, Tuple, Optional, Union
from genai_prices import data_snapshot, Usage
from genai_prices.types import AbstractUsage, CalcPrice, ConditionalPrice, ModelInfo, Provider, ModelPrice, TieredPrices
try:
    from genai_prices.types import calc_mtok_price
except ImportError:
    from genai_prices.types import calc_unit_price

    def calc_mtok_price(price, count, total_input_tokens):
        return calc_unit_price(price, count, total_input_tokens, per=1_000_000)
from md2irc import md2irc
from pyylmao.config import BASE_DIR
from art import text2art
import time  # Add this import for timestamp handling

CACHE_FILE = os.path.join(BASE_DIR, 'assets/llm_prices/cache.pkl')

def load_cache():
    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE, "rb") as f:
            return pickle.load(f)
    return {}

def save_cache(cache):
    with open(CACHE_FILE, "wb") as f:
        pickle.dump(cache, f)

CACHE = load_cache()

class OpenRouterCalcPrice():
    input_price: Decimal
    output_price: Decimal
    total_price: Decimal
    cache_write_price: Decimal | None
    cache_read_price: Decimal | None
    input_audio_price: Decimal | None
    cache_audio_read_price: Decimal | None
    output_audio_price: Decimal | None

    def __init__(self, **kwargs):
        for k, v in kwargs.items():
            setattr(self, k, v) 

class OpenRouterPrice:
    input_mtok: Decimal | TieredPrices | None = None
    cache_write_mtok: Decimal | TieredPrices | None = None
    cache_read_mtok: Decimal | TieredPrices | None = None
    output_mtok: Decimal | TieredPrices | None = None
    input_audio_mtok: Decimal | TieredPrices | None = None
    cache_audio_read_mtok: Decimal | TieredPrices | None = None
    output_audio_mtok: Decimal | TieredPrices | None = None
    requests_kcount: Decimal | None = None
    """price in USD per thousand requests"""

    def __init__(self, price_data: Union[Dict, ModelPrice]):
        if isinstance(price_data, dict):
            # convert to Decimal if possible
            for k, v in price_data.items():
                if v is not None:
                    try:
                        setattr(self, k, Decimal(str(v)))
                    except Exception:
                        pass

        elif isinstance(price_data, ModelPrice):
            self.input_mtok = price_data.input_mtok
            self.output_mtok = price_data.output_mtok
            self.cache_read_mtok = price_data.cache_read_mtok
            self.cache_write_mtok = price_data.cache_write_mtok
            self.cache_audio_read_mtok = price_data.cache_audio_read_mtok
            self.output_audio_mtok = price_data.output_audio_mtok
            self.input_audio_mtok = price_data.input_audio_mtok

    def calc_price(self, usage: AbstractUsage) -> OpenRouterCalcPrice:
        """Calculate the price of usage in USD with this model price."""
        input_price = Decimal(0)
        output_price = Decimal(0)
        cache_write_price = Decimal(0)
        cache_read_price = Decimal(0)
        input_audio_price = Decimal(0)
        cache_audio_read_price = Decimal(0)
        output_audio_price = Decimal(0)

        if uncached_input_tokens := usage.input_tokens:
            if cache_write_tokens := usage.cache_write_tokens:
                uncached_input_tokens -= cache_write_tokens
            if cache_read_tokens := usage.cache_read_tokens:
                uncached_input_tokens -= cache_read_tokens

            if uncached_input_tokens < 0:
                raise ValueError('uncached_input_tokens cannot be negative')
            input_price += calc_mtok_price(self.input_mtok, uncached_input_tokens, uncached_input_tokens)

        output_price += calc_mtok_price(self.output_mtok, usage.output_tokens, usage.output_tokens)
        cache_write_price = calc_mtok_price(self.cache_write_mtok, usage.cache_write_tokens, usage.cache_write_tokens)
        cache_read_price = calc_mtok_price(self.cache_read_mtok, usage.cache_read_tokens, usage.cache_read_tokens)
        input_audio_price = calc_mtok_price(self.input_audio_mtok, usage.input_audio_tokens, usage.input_audio_tokens)
        cache_audio_read_price = calc_mtok_price(self.cache_audio_read_mtok, usage.cache_audio_read_tokens, usage.cache_audio_read_tokens)
        output_audio_price += calc_mtok_price(self.output_audio_mtok, usage.output_audio_tokens, usage.output_audio_tokens)

        total_price = input_price + output_price + cache_write_price + cache_read_price + input_audio_price + cache_audio_read_price + output_audio_price

        if self.requests_kcount is not None:
            total_price += self.requests_kcount / 1000

        return OpenRouterCalcPrice(
            input_price=input_price,
            output_price=output_price,
            total_price=total_price,
            cache_write_price=cache_write_price,
            cache_read_price=cache_read_price,
            input_audio_price=input_audio_price,
            cache_audio_read_price=cache_audio_read_price,
            output_audio_price=output_audio_price,
        )


def _fmt_usd(n: Union[Decimal, TieredPrices]) -> str:
    if isinstance(n, TieredPrices):
        n = n.base
    try:
        if n == 0:
            return "$0"
        s = f"{n:.10f}".rstrip('0').rstrip('.')
        return f"${s}"
    except Exception as e:
        print("couldnt format price:", n)
        return "$?"


def _per_k(rate_mtok: Any) -> Optional[Decimal]:
    # Convert a per-million-tokens price to per-1K tokens
    if rate_mtok is None:
        return None
    if isinstance(rate_mtok, dict):
        base = rate_mtok.get("base")
        if base is None:
            return None
        return (Decimal(str(base)) / Decimal(1000))
    return (Decimal(str(rate_mtok)) / Decimal(1000))

def _parse_args(rest: str, known_providers) -> Dict[str, Any]:
    import re
    s = rest or ""
    pairs = re.findall(r"(\w+)\s*=\s*(\w+)", s)
    out: Dict[str, Any] = {}

    def set_tokens(key: str, val: str):
        try:
            n = int(val)
        except Exception:
            return
        if key in ("input", "in", "prompt", "prompt_tokens"):
            out["input_tokens"] = n
        elif key in ("output", "out", "completion", "completion_tokens"):
            out["output_tokens"] = n
        elif key in ("cache", "cached", "cache_read", "cache_read_tokens"):
            out["cache_read_tokens"] = n
        elif key in ("cache_write", "cache_creation", "cache_write_tokens"):
            out["cache_write_tokens"] = n

    for k, v in pairs:
        set_tokens(k.lower(), v)

    s = re.sub(r"\b\w+\s*=\s*\w+\b", " ", s)
    s = " ".join(s.split())
    parts = s.split(" ") if s else []

    provider = None
    model_ref = None

    if len(parts) == 1:
        model_ref = parts[0]
    elif len(parts) >= 2:
        cand0 = parts[0].lower()
        if cand0 in known_providers:
            provider = cand0
            model_ref = parts[1]
        else:
            prov_idx = None
            for i, p in enumerate(parts):
                lp = p.lower()
                if lp in known_providers:
                    provider = lp
                    prov_idx = i
                    break
            if prov_idx is not None:
                remaining = [parts[j] for j in range(len(parts)) if j != prov_idx]
                if remaining:
                    model_ref = remaining[-1]
            else:
                model_ref = parts[-1]

    out["provider"] = provider
    out["model_ref"] = model_ref
    return out


class ModelMatch:
    def __init__(self, provider: Provider, model: ModelInfo):
        self.provider = provider
        self.model = model
        self.prices = model.prices

def get_providers_and_models(model_ref: str) -> List[ModelMatch]:
    """Return all (provider, model) pairs that match the given model_ref."""
    snapshot = data_snapshot.get_snapshot()
    results = []
    for provider in snapshot.providers:
        try:
            model = provider.find_model(model_ref)
            if model is not None:
                results.append(ModelMatch(provider, model))
        except Exception:
            continue
    return results


def _table_row(cells: List[str]) -> str:
    return "| " + " | ".join(cells) + " |"


def _md_sep(n: int) -> str:
    return "| " + " | ".join(["---"] * n) + " |"


def _show_rates(matches: list[dict]) -> List[str]:
    rows: List[List[str]] = []
    for match in matches:
        provider_obj = match.get("provider")
        prices = match.get("prices")
        if not isinstance(prices, ModelPrice):
            continue

        provider_id = getattr(provider_obj, "id", str(provider_obj))
        in_k = getattr(prices, "input_mtok", None)
        out_k = getattr(prices, "output_mtok", None)
        cr_k = getattr(prices, "cache_read_mtok", None)
        cw_k = getattr(prices, "cache_write_mtok", None)
        cells = [
            provider_id,
            _fmt_usd(in_k) if in_k is not None else "-",
            _fmt_usd(out_k) if out_k is not None else "-",
            _fmt_usd(cr_k) if cr_k is not None else "-",
            _fmt_usd(cw_k) if cw_k is not None else "-",
        ]
        rows.append(cells)

    if not rows:
        return ["- no matching providers"]

    # Determine which columns to include (always include Provider, check others for non-"-")
    headers = ["Provider", "In $/MTok", "Out $/MTok", "Cache Read $/MTok", "Cache Write $/MTok"]
    include_cols = [True] + [any(row[i] != "-" for row in rows) for i in range(1, len(headers))]
    headers = [h for i, h in enumerate(headers) if include_cols[i]]
    rows = [[cell for i, cell in enumerate(row) if include_cols[i]] for row in rows]

    lines = []
    lines.append(_table_row(headers))
    lines.append(_md_sep(len(headers)))
    for r in rows:
        lines.append(_table_row(r))
    return lines

def _show_costs(usage: Dict[str, int], entries: List[Dict[str, Any]]) -> List[str]:
    rows: List[List[str]] = []

    for match in entries:
        model = match.get("model_id") or match.get("model")
        provider = match.get("provider")
        prices = match.get("prices")

        if not all((provider, model, prices)) or not isinstance(prices, ModelPrice):
            continue

        or_price = OpenRouterPrice(prices)

        costs = or_price.calc_price(usage=Usage(
            input_tokens=int(usage.get("input_tokens", 0) or 0),
            cache_read_tokens=int(usage.get("cache_read_tokens", 0) or 0),
            cache_write_tokens=int(usage.get("cache_write_tokens", 0) or 0),
            output_tokens=int(usage.get("output_tokens", 0) or 0),
        ))

        total = costs.total_price
        i = costs.input_price
        o = costs.output_price
        cr = costs.cache_read_price
        cw = costs.cache_write_price

        provider_id = getattr(provider, "id", str(provider))
        cells = [
            provider_id,
            _fmt_usd(total),
            _fmt_usd(i) if i else "-",
            _fmt_usd(o) if o else "-",
            _fmt_usd(cr) if cr else "-",
            _fmt_usd(cw) if cw else "-",
        ]
        rows.append(cells)

    if not rows:
        return []

    # Determine which columns to include (always include Provider and Total, check others for non-"-")
    headers = ["Provider", "Total", "In", "Out", "Cache Read", "Cache Write"]
    include_cols = [True, True] + [any(row[i] != "-" for row in rows) for i in range(2, len(headers))]
    headers = [h for i, h in enumerate(headers) if include_cols[i]]
    rows = [[cell for i, cell in enumerate(row) if include_cols[i]] for row in rows]

    lines = []
    lines.append(_table_row(headers))
    lines.append(_md_sep(len(headers)))
    for r in rows:
        lines.append(_table_row(r))
    return lines

def get_openrouter_data(model_ref: str) -> Dict[str, Any]:
    key = model_ref  # Use model_ref as the cache key
    now = time.time()
    if key in CACHE:
        result, timestamp = CACHE[key]
        if now - timestamp < 3600:  # 1 hour TTL
            return result
    # Fetch new data if not cached or expired
    print("Fetching OpenRouter model data...")
    resp = requests.get("https://openrouter.ai/api/v1/models", timeout=10)
    resp.raise_for_status()
    data = resp.json()
    model_prices = {}

    for model in data.get("data", []):
        if not isinstance(model, dict):
            continue

        fqn = model.get("id")
        if not fqn:
            raise ValueError(f"Model entry missing 'id' field: {json.dumps(model)}")

        pricing: Dict[str, Any] = model.get("pricing", {})
        field_names = ["prompt", "completion", "input_cache_read", "input_cache_write", "audio"]

        for field in field_names:
            try:
                tok = float(pricing[field])
                mtok = Decimal(str(tok)) * Decimal("1000000")
                pricing[field] = mtok
            except Exception:
                pricing[field] = None

        provider, model_id = fqn.split("/", 1)
        model_prices[model_id] = {
            "model_id": model_id,
            "provider": "/".join(["openrouter", provider]),
            "prices": ModelPrice(
                input_mtok=pricing.get("prompt"),
                output_mtok=pricing.get("completion"),
                cache_read_mtok=pricing.get("input_cache_read"),
                cache_write_mtok=pricing.get("input_cache_write"),
                input_audio_mtok=pricing.get("audio"),
            )
        }
    # Cache the result with timestamp and save
    CACHE[key] = (model_prices, now)
    save_cache(CACHE)
    return model_prices

def openrouter_price(model_ref: str) -> Optional[ModelPrice]:
    model_prices = get_openrouter_data(model_ref)
    model = model_prices.get(model_ref)
    if not isinstance(model, dict) or "prices" not in model:
        return None
    return model['prices']

class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'^\$llm (.+)$'

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        args = self.args
        channel = self.event.channel if self.event else ''
        nickname = self.event.nickname if self.event else ''
        username = self.event.username if self.event else ''
        hostname = self.event.hostname if self.event else ''

        # args[0] contains the rest of the line per pattern
        rest = args[0] if args else ""

        providers = data_snapshot.get_snapshot().providers
        parsed = _parse_args(rest, providers)
        model_ref = parsed.get("model_ref")
        provider_filter = (parsed.get("provider") or "").lower() or None

        if not model_ref:
            print("usage: $llm [&lt;provider&gt;] [input=.. cached=.. cache_write=.. output=..] &lt;model&gt;")
            return

        results = get_providers_and_models(model_ref)

        entries = []
        for entry in results:
            entries.append({
                "provider": entry.provider,
                "model": entry.model,
                "prices": entry.model.prices,
            })

        if len(entries) == 0:
            # Check OpenRouter as a fallback
            model_prices = get_openrouter_data(model_ref)
            model_data = model_prices.get(model_ref)
            if model_data:
                entries.append(model_data)

        if len(entries) == 0:
            print(f"\x0304no matches for model '{model_ref}'")
            return

        have_usage = any(k in parsed for k in ("input_tokens","output_tokens","cache_read_tokens","cache_write_tokens"))

        out_lines: List[str] = []

        header = str(text2art(f"llm-prices for '{model_ref}'", 'fancy63'))
        header = f'\x1d{header}\x1d'
        if provider_filter:
            header += f" @ {provider_filter}"
        out_lines.append(header)

        # Blank line before table
        out_lines.append("")

        if have_usage:
            usage = {
                "input_tokens": int(parsed.get("input_tokens", 0) or 0),
                "cache_read_tokens": int(parsed.get("cache_read_tokens", 0) or 0),
                "cache_write_tokens": int(parsed.get("cache_write_tokens", 0) or 0),
                "output_tokens": int(parsed.get("output_tokens", 0) or 0),
            }
            for line in _show_costs(usage, entries):
                out_lines.append(line)
        else:
            for line in _show_rates(entries):
                out_lines.append(line)

        output = "\n".join(out_lines)

        try:
            text = md2irc(output.strip())
            if isinstance(text, bytes):
                text = text.decode('utf-8')
            print(text)
            return
        except Exception:
            pass

