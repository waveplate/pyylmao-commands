"""Model configuration, chat history, attachments, and IRC output helpers."""

import ast
import asyncio
import base64
import datetime
import json
import logging
import math
import mimetypes
import os
import re
import time
from copy import copy
from decimal import Decimal
from functools import cache
from typing import Any, Dict, List, Optional, Set, Tuple, Type, TypeVar, Union, cast
from zoneinfo import ZoneInfo

import aiohttp
import llm
import pydash
import regex
from genai_prices import Usage, calc_price
from genai_prices.types import CalcPrice, ModelPrice
from llm.default_plugins.openai_models import Chat
from llm.models import Model
from pydantic import BaseModel
from pyylmao.acl import Role
from pyylmao.chat_history import ChatMessage, get_chat_history_store
from pyylmao.helpers import md2irc
from pyylmao.helpers.md2irc import visible_width
from pyylmao.kv.backends.sqlite import KvContext

logger = logging.getLogger(__name__)

T = TypeVar("T")

_proc_start_t = time.time()
_kv = KvContext("commands.gpt")
_tz = ZoneInfo(_kv.get("timezone", default="America/Chicago").unwrap())

# Same pattern as Command.pattern in __init__.py - group 4 is the actual message
_CMD_RE = re.compile(
    r'^(?![\s\S]*[\x00-\x1f\x7f-\x9f])(@|@@)?([\w\-\./:]+)(?(1)|,)\s*((?:(?:\+\w+|\w+=(?:"[^"]*"|\S+))\s*)*)\s*(.*)$',
    #    r'^(@|\x0f?@@)?([\w\-\./:]+)(?(1)|[,:])\s*((?:(?:\+\w+|\w+=(?:"[^"]*"|\S+))\s*)*)\s*(.*)$',
    re.DOTALL,
)


def _clean_display_message(entry) -> str:
    msg = entry.message or ""
    # Cleaned GPT commits already contain only the actual message (model is known FQN).
    # Raw IRC logs have model UNKNOWN and still contain trigger + hyperparams, so strip them.
    # Only touch model context rendering, never stored data.
    if entry.role == "user" and entry.model == "UNKNOWN":
        match = _CMD_RE.match(msg)
        if match and match.group(4).strip():
            return match.group(4).strip()
    return msg


def _format_history_line(entry) -> str:
    time_str = datetime.datetime.fromtimestamp(entry.ts, tz=_tz).strftime("%H:%M")
    prefix = entry.prefix or " "
    return f"{time_str} <{prefix}{entry.nickname}> {_clean_display_message(entry)}"


def _proc_elapsed(label: str = "") -> float:
    elapsed = max(time.time() - _proc_start_t, 0.0)
    if label:
        logger.info(f"[{elapsed:.3f}s] {label}")
    return elapsed


def get_state_codes(state):
    codes = ""
    if state.get("bold"):
        codes += "\x02"
    if state.get("italic"):
        codes += "\x1d"
    if state.get("underline"):
        codes += "\x1f"
    if state.get("reverse"):
        codes += "\x16"
    if state.get("color"):
        codes += "\x03" + state["color"]
        if state.get("bg"):
            codes += "," + state["bg"]
    return codes


def irc_wrap(text: str, width: int) -> list:
    graphemes = regex.findall(r"\X", text)
    lines = []
    current_line = []
    current_width = 0
    current_state = {
        "bold": False,
        "italic": False,
        "underline": False,
        "color": None,
        "bg": None,
        "reverse": False,
    }
    i = 0
    while i < len(graphemes):
        grapheme = graphemes[i]
        g_width = visible_width(grapheme)
        if grapheme == "\x03":
            i += 1
            fg = ""
            while i < len(graphemes) and graphemes[i].isdigit():
                fg += graphemes[i]
                i += 1
            bg = ""
            if i < len(graphemes) and graphemes[i] == ",":
                i += 1
                while i < len(graphemes) and graphemes[i].isdigit():
                    bg += graphemes[i]
                    i += 1
            if fg:
                current_state["color"] = fg
            if bg:
                current_state["bg"] = bg
            if not fg and not bg:
                current_state["color"] = None
                current_state["bg"] = None
            current_line.append("\x03" + fg + ("," + bg if bg else ""))
            continue
        elif grapheme in "\x02\x1d\x1f\x16":
            if grapheme == "\x02":
                current_state["bold"] = not current_state["bold"]
            elif grapheme == "\x1d":
                current_state["italic"] = not current_state["italic"]
            elif grapheme == "\x1f":
                current_state["underline"] = not current_state["underline"]
            elif grapheme == "\x16":
                current_state["reverse"] = not current_state.get("reverse", False)
            current_line.append(grapheme)
            i += 1
            continue
        elif grapheme == "\x0f":
            current_state = {
                "bold": False,
                "italic": False,
                "underline": False,
                "color": None,
                "bg": None,
                "reverse": False,
            }
            current_line.append(grapheme)
            i += 1
            continue
        else:
            if current_width + g_width > width and current_line:
                last_space_idx = -1
                for j in range(len(current_line) - 1, -1, -1):
                    if current_line[j] == " ":
                        last_space_idx = j
                        break
                if last_space_idx != -1:
                    lines.append("".join(current_line[:last_space_idx]))
                    remaining = current_line[last_space_idx + 1 :] + [grapheme]
                    state_codes = get_state_codes(current_state)
                    current_line = (
                        ([state_codes] + remaining) if state_codes else remaining
                    )
                    current_width = sum(visible_width(g) for g in current_line)
                else:
                    lines.append("".join(current_line))
                    state_codes = get_state_codes(current_state)
                    current_line = (
                        ([state_codes] + [grapheme]) if state_codes else [grapheme]
                    )
                    current_width = g_width
            else:
                current_line.append(grapheme)
                current_width += g_width
            i += 1
    if current_line:
        lines.append("".join(current_line))
    return lines


def irc_print(
    *text, colour="", end="\n", markdown=False, _wrap_width: Optional[int] = None
):
    if not text:
        return
    wrap_width = _wrap_width or _kv.get("wrap_width", default=100).expect(int)
    text = " ".join(str(t) for t in text)
    text = text.strip("\n")
    colour_codes = ""
    options = _kv.get("md2irc", default={}).expect(dict)
    if colour:
        colour_codes = f"\x03{colour}"
        if markdown:
            options["text_fg"] = colour
            text = md2irc(text, **options)
            if isinstance(text, bytes):
                text = text.decode("utf-8", errors="replace")
    # splitlines() treats the IRC italic code (\x1d) as a line separator.
    for line in text.split("\n"):
        sublines = irc_wrap(line, width=wrap_width)
        for subline in sublines:
            print(f"{colour_codes}{subline}", flush=True)


def _model_kv_key(value: Optional[str]) -> Optional[str]:
    if not isinstance(value, str) or not value:
        return None
    return value.replace(".", "-")


def _dedupe(items: list[Optional[str]]) -> list[str]:
    out = []
    for item in items:
        if isinstance(item, str) and item and item not in out:
            out.append(item)
    return out


def _normalized_fqn_key(fqn_key: Optional[str]) -> Optional[str]:
    if not fqn_key:
        return None
    norm_parts = []
    for part in fqn_key.split("/"):
        if not norm_parts or norm_parts[-1] != part:
            norm_parts.append(part)
    return "/".join(norm_parts)


_ROUTING_VARIANTS = frozenset({"floor", "nitro", "exacto", "online"})


def _catalog_model_id(model_id: str) -> str:
    """Routing variants share metadata; catalog variants such as :free do not."""
    parts = model_id.split(":")
    return ":".join(
        [parts[0], *(part for part in parts[1:] if part not in _ROUTING_VARIANTS)]
    )


def _resolve_model(trigger: str) -> Model:
    try:
        return llm.get_model(trigger)
    except llm.UnknownModelError as error:
        # Aliases to routing variants are absent from llm's registered catalog too.
        aliases_path = llm.user_dir() / "aliases.json"
        aliases = json.loads(aliases_path.read_text()) if aliases_path.is_file() else {}
        requested = aliases.get(trigger, trigger)
        catalog_id = _catalog_model_id(requested)
        candidates = _dedupe(
            [catalog_id, f"openrouter/{catalog_id}" if "/" in catalog_id else None]
        )
        for candidate in candidates:
            try:
                base_model = llm.get_model(candidate)
            except llm.UnknownModelError:
                continue
            if not _is_openrouter_model(base_model):
                continue
            suffix = "".join(
                f":{part}"
                for part in requested.split(":")[1:]
                if part in _ROUTING_VARIANTS
            )
            model = copy(base_model)
            model.model_id += suffix
            base_name = getattr(
                base_model, "model_name", None
            ) or base_model.model_id.removeprefix("openrouter/")
            requested_name = requested.removeprefix("openrouter/")
            model.model_name = (
                requested_name
                if _catalog_model_id(requested_name) == base_name
                else base_name + suffix
            )
            return model
        raise error


def _is_openrouter_model(model: Model) -> bool:
    return model.model_id.startswith("openrouter/") or "openrouter.ai" in (
        getattr(model, "api_base", None) or ""
    )


def model_kv_candidates(
    trigger: Optional[str],
    fqn: Optional[str] = None,
    resolved: Optional[str] = None,
    *,
    alias_first: bool = True,
) -> list[str]:
    alias = _model_kv_key(trigger)
    fqn_key = _model_kv_key(fqn)
    resolved_key = _model_kv_key(resolved)
    norm_fqn = _normalized_fqn_key(fqn_key)
    keys = (
        [alias, fqn_key, resolved_key, norm_fqn, trigger]
        if alias_first
        else [fqn_key, resolved_key, norm_fqn, alias, trigger]
    )
    return _dedupe(keys + [_catalog_model_id(key) for key in keys if key])


class PyyModelPrice:
    @staticmethod
    def _coerce_to_float(value: Any) -> float:
        try:
            if value is None:
                return float("inf")
            return float(value)
        except (TypeError, ValueError):
            return float("inf")

    def __init__(self, **kwargs):
        self.input_mtok: float = self._coerce_to_float(
            kwargs.get("input_mtok", float("inf"))
        )
        self.output_mtok: float = self._coerce_to_float(
            kwargs.get("output_mtok", float("inf"))
        )
        self.input_audio_mtok: float = self._coerce_to_float(
            kwargs.get("input_audio_mtok", float("inf"))
        )
        self.cache_read_mtok: float = self._coerce_to_float(
            kwargs.get("cache_read_mtok", float("inf"))
        )
        self.cache_write_mtok: float = self._coerce_to_float(
            kwargs.get("cache_write_mtok", float("inf"))
        )

    @property
    def is_valid(self) -> bool:
        return math.isfinite(self.input_mtok) and math.isfinite(self.output_mtok)

    def has_pricing(self) -> bool:
        return self.is_valid

    def __bool__(self) -> bool:
        return self.is_valid

    def from_modelprice(self, mp: ModelPrice):
        if mp is not None:
            for attr in dir(self):
                if (
                    not attr.startswith("_")
                    and isinstance(getattr(self, attr), float)
                    and hasattr(mp, attr)
                ):
                    val = getattr(mp, attr)
                    if val is not None:
                        setattr(self, attr, self._coerce_to_float(val))
        return self

    def to_modelprice(self) -> ModelPrice:
        return ModelPrice(
            input_mtok=(
                Decimal(str(self.input_mtok))
                if math.isfinite(self.input_mtok)
                else None
            ),
            output_mtok=(
                Decimal(str(self.output_mtok))
                if math.isfinite(self.output_mtok)
                else None
            ),
            input_audio_mtok=(
                Decimal(str(self.input_audio_mtok))
                if math.isfinite(self.input_audio_mtok)
                else None
            ),
            cache_read_mtok=(
                Decimal(str(self.cache_read_mtok))
                if math.isfinite(self.cache_read_mtok)
                else None
            ),
            cache_write_mtok=(
                Decimal(str(self.cache_write_mtok))
                if math.isfinite(self.cache_write_mtok)
                else None
            ),
        )

    def calc_price(self, usage: Usage) -> CalcPrice:
        details = self.to_modelprice()
        return details.calc_price(usage)

    def __str__(self):
        if not self.is_valid:
            return "No pricing info"
        parts = []
        for attr in (
            "input_mtok",
            "output_mtok",
            "input_audio_mtok",
            "cache_read_mtok",
            "cache_write_mtok",
        ):
            value = getattr(self, attr)
            if math.isfinite(value):
                parts.append(f"{attr}={value}")
        return ", ".join(parts) if parts else "No pricing info"


_model_cache = {}
_last_aliases_mtime = 0.0


@cache
def _known_model_triggers() -> frozenset[str]:
    return frozenset(llm.get_model_aliases())


def _check_aliases_changed():
    global _last_aliases_mtime
    try:
        path = llm.user_dir() / "aliases.json"
        if os.path.isfile(path):
            mtime = os.path.getmtime(path)
            if mtime > _last_aliases_mtime:
                _last_aliases_mtime = mtime
                _model_cache.clear()
                _known_model_triggers.cache_clear()
    except Exception:
        pass


class PyyModel:
    builtin_default = "14"

    def __new__(cls, trigger: str):
        _check_aliases_changed()
        if trigger in _model_cache:
            return _model_cache[trigger]
        instance = super().__new__(cls)
        _model_cache[trigger] = instance
        instance._initialized = False
        return instance

    def __init__(self, trigger: str):
        if getattr(self, "_initialized", False):
            return
        try:
            self.trigger = trigger
            self._model = _resolve_model(trigger)
            self.resolved = self._model.model_id
            if "/" in self.resolved:
                self.provider = self.resolved.split("/")[0]
            else:
                self.provider = "openai"
            parts = self.resolved.split("/")
            if len(parts) >= 3:
                self.namespace = parts[1]
                self.model_id = "/".join(parts[2:])
            elif len(parts) == 2:
                self.namespace = parts[0]
                self.model_id = parts[1]
            else:
                self.namespace = "openai"
                self.model_id = parts[0]
            fqn = self.get_fqn()
            candidates = model_kv_candidates(
                self.trigger, fqn, self.resolved, alias_first=True
            )
            kv_pricing = None
            for cand in candidates:
                val = _kv.get(["_overrides", cand, "_pricing"], default=None).expect()
                if val:
                    cand_pricing = normalize_priceinfo(val)
                    if cand_pricing.is_valid:
                        self.pricing = cand_pricing
                        kv_pricing = val
                        break
            if not getattr(self, "pricing", None) or not self.pricing.is_valid:
                _data = (
                    get_openrouter_model(self._model)
                    if _is_openrouter_model(self._model)
                    else get_model_data(self._model.model_id)
                )
                if not _is_openrouter_model(self._model) and (
                    not _data
                    or not _data.get("pricing")
                    or not _data.get("pricing").is_valid
                ):
                    try:
                        self._model = cast(Chat, self._model)
                        _data = get_openrouter_model(self._model)
                    except Exception:
                        _data = None
                if _data and _data.get("pricing") and _data.get("pricing").is_valid:
                    self.model_id = _data.get("model_id")
                    self.namespace = _data.get("namespace")
                    self.pricing = _data.get("pricing")
                    self.model_id += "".join(
                        f":{part}"
                        for part in self.resolved.split(":")[1:]
                        if part in _ROUTING_VARIANTS
                    )
                else:
                    raise ValueError(
                        f"Error getting model data/pricing for '{self.resolved}'"
                    )
            self.colour = self.get_ns_colour()
            self._initialized = True
        except Exception as e:
            _model_cache.pop(trigger, None)
            raise ValueError(f"Error loading '{trigger}': {e}") from e

    def __getattr__(self, name):
        model = self.__dict__.get("_model")
        if model is not None and hasattr(model, name):
            return getattr(model, name)
        raise AttributeError(
            f"'{self.__class__.__name__}' object has no attribute '{name}'"
        )

    def model(self):
        return self._model

    def get_fqn(self) -> str:
        fqn = [self.provider, self.namespace, self.model_id]
        fqn = [str(part) for part in fqn if isinstance(part, str)]
        return "/".join(fqn)

    def get_ns_colour(self, default: Optional[str] = None) -> str:
        try:
            candidates = model_kv_candidates(
                self.trigger, self.get_fqn(), self.resolved, alias_first=True
            )
            colour_map = _kv.get("_colours", default={}).expect(dict)
            for cand in candidates:
                colour = _kv.get(["_overrides", cand, "colour"], default=None).expect()
                if colour is not None:
                    return str(colour)
                if cand in colour_map:
                    return str(colour_map[cand])
            default_colour = default or colour_map.get("default", self.builtin_default)
        except Exception as e:
            logger.warning(
                f"Error loading namespace colours from KV: {e}", exc_info=True
            )
            return self.builtin_default
        if self.namespace in colour_map:
            return str(colour_map[self.namespace])
        colour = default_colour or self.builtin_default
        return colour

    def __str__(self):
        output = [
            f"Model Trigger: {self.trigger}",
            f"Resolved Model: {self.resolved}",
            f"Fully Qualified Name: {self.get_fqn()}",
        ]
        if self.pricing.is_valid:
            for attr in (
                "input_mtok",
                "output_mtok",
                "input_audio_mtok",
                "cache_read_mtok",
                "cache_write_mtok",
            ):
                value = getattr(self.pricing, attr)
                if math.isfinite(value):
                    output.append(f"  {attr}: {value}")
        return "\n".join(output)


class PyyChatMsg:
    def __init__(
        self,
        ts: Union[int, float],
        role: str,
        channel: str,
        message: str,
        nickname: str,
        username: str,
        hostname: str,
        model: Optional[str] = None,
        event_type: str = "pubmsg",
        prefix: str = "",
        msg_id: str = "",
        reply_to: str = "",
        user_role: Role = Role.UNREGISTERED,
    ):
        self.ts = int(ts)
        self.role = role
        self.channel = channel
        self.nickname = nickname
        self.username = username
        self.hostname = hostname
        self.message = message
        self.model = model or "UNKNOWN"
        self.event_type = event_type
        self.prefix = prefix
        self.msg_id = msg_id
        self.reply_to = reply_to
        self.user_role = user_role

    def commit(self):
        if self.role == "user":
            role = self.role
        else:
            role = "bot" if self.role == "assistant" else self.role
        prefix = self.prefix
        if role == "bot":
            try:
                from pyylmao.adapters.irc import get_current_user_prefix

                prefix = get_current_user_prefix(self.channel, self.nickname)
            except Exception:
                logger.debug("Could not resolve current bot IRC prefix", exc_info=True)
        get_chat_history_store().record(
            ChatMessage.from_mapping(
                {
                    "role": role,
                    "nickname": self.nickname,
                    "message": self.message,
                    "ts": self.ts,
                    "username": self.username,
                    "hostname": self.hostname,
                    "channel": self.channel,
                    "model": self.model,
                    "event_type": self.event_type,
                    "prefix": prefix,
                    "reply_to": self.reply_to,
                    "msg_id": self.msg_id,
                }
            )
        )

    def __iter__(self):
        yield "ts", self.ts
        yield "role", self.role
        yield "channel", self.channel
        yield "nickname", self.nickname
        yield "username", self.username
        yield "hostname", self.hostname
        yield "message", self.message
        yield "model", self.model
        yield "event_type", self.event_type
        yield "prefix", self.prefix
        yield "msg_id", self.msg_id
        yield "reply_to", self.reply_to
        yield "user_role", self.user_role.name

    def __str__(self):
        time_str = datetime.datetime.fromtimestamp(self.ts, tz=_tz).strftime("%H:%M")
        prefix = self.prefix or " "
        return f"{time_str} <{prefix}{self.nickname}> {self.message}"


class PyyChatLog:
    def __init__(self, channel: str, current_prompt_id: str, n: Optional[int] = None):
        self.channel = channel
        self.current_prompt_id = current_prompt_id
        self.n = _kv.get("history_len", default=5).expect(int) if n is None else n
        self._history: list[PyyChatMsg] = self._load_history()[-10000:]

    def _load_history(self):
        cutoff = _kv.get("history_cutoff", default=None).expect()
        history = get_chat_history_store().recent(self.channel, limit=10000)
        entries = []
        for h in history:
            if cutoff is not None and h.ts < cutoff:
                continue
            role = h.role
            if role == "bot":
                role = "assistant"
            entries.append(
                PyyChatMsg(
                    ts=h.ts,
                    role=role,
                    channel=self.channel,
                    nickname=h.nickname,
                    username=h.username,
                    hostname=h.hostname,
                    message=h.message,
                    model=h.model or "UNKNOWN",
                    event_type=h.event_type,
                    prefix=h.prefix,
                    msg_id=h.msg_id,
                    reply_to=h.reply_to,
                )
            )
        # Dedupe by msg_id: raw IRC log + cleaned GPT commit share the same msg_id.
        # Prefer the cleaned commit (known model FQN) which holds only the actual message.
        # This is what makes model context show only the message, not trigger/params.
        deduped: list[PyyChatMsg] = []
        index_by_id: dict[str, int] = {}
        for entry in entries:
            mid = entry.msg_id
            if mid and mid in index_by_id:
                idx = index_by_id[mid]
                existing = deduped[idx]
                if entry.model != "UNKNOWN" or existing.model == "UNKNOWN":
                    deduped[idx] = entry
            else:
                if mid:
                    index_by_id[mid] = len(deduped)
                deduped.append(entry)
        entries = deduped
        # Other IRC traffic can arrive while this request is being prepared.
        # Keep the current prompt separate from older history wherever it is.
        if self.current_prompt_id:
            entries = [
                entry for entry in entries if entry.msg_id != self.current_prompt_id
            ]
        gpt_ids = get_chat_history_store().invocation_ids(self.channel, limit=10000)
        filtered_entries = []
        for entry in entries:
            if entry.role == "user":
                if entry.msg_id not in gpt_ids:
                    continue
                # Harden against false marks from before fix: ANY 'word: msg' used to be marked.
                # Known-model commits are always true. Raw logs (model ''/UNKNOWN) must have valid model trigger.
                if entry.model != "UNKNOWN":
                    filtered_entries.append(entry)
                    continue
                match = _CMD_RE.match(entry.message)
                trig = match.group(2) if match else None
                catalog_trigger = _catalog_model_id(trig) if trig else ""
                if trig and any(
                    key in _known_model_triggers()
                    for key in (trig, catalog_trigger, f"openrouter/{catalog_trigger}")
                ):
                    filtered_entries.append(entry)
                # else: false mark (e.g. 'wickermane: ...'), skip
            elif entry.role == "assistant":
                if entry.reply_to in gpt_ids and entry.message.strip():
                    filtered_entries.append(entry)
        return filtered_entries

    def limit(self, n: Optional[int] = None):
        if n is not None:
            self.n = n
        return self.n

    def last(self, n: Optional[int] = None) -> list[PyyChatMsg]:
        if n is None:
            n = self.n
        if n > 0:
            return self._history[-n:]
        return []

    def context(self, prompt: PyyChatMsg, commit: bool = False) -> str:
        prompt_time = datetime.datetime.fromtimestamp(prompt.ts, tz=_tz).strftime(
            "%H:%M"
        )
        prompt_lines = [
            "Current date and time: "
            + datetime.datetime.now(_tz).strftime("%A, %B %d %Y @ %I:%M %p %Z"),
            "-----------",
            "Older IRC Chat History:",
            *[_format_history_line(msg) for msg in self],
            "-----------",
            f"NEW message from {prompt.channel}:",
            f"ROLE: {prompt.user_role.name}",
            f"{prompt_time} <{prompt.prefix or ' '}{prompt.nickname}> {prompt.message}",
            "~",
            f"Your nickname: {bot_nickname_with_prefix(prompt.channel)}",
            "Your response (message only, do not include nickname):\n",
        ]
        if commit:
            self.commit(prompt)
        return "\n".join(prompt_lines)

    def commit(self, entry: PyyChatMsg):
        entry.commit()
        self._history.append(entry)

    def __iter__(self):
        yield from self.last()

    def __str__(self):
        return "\n".join(str(msg) for msg in list(self))


def normalize_priceinfo(pricing_dict: dict) -> PyyModelPrice:
    attrkeys = {
        "input_cache_read": "cache_read_mtok",
        "input_cache_write": "cache_write_mtok",
        "audio": "input_audio_mtok",
        "prompt": "input_mtok",
        "input": "input_mtok",
        "completion": "output_mtok",
        "output": "output_mtok",
    }
    prices = {}
    for k, v in pricing_dict.items():
        try:
            val = float(v)
        except (TypeError, ValueError):
            continue
        if k in attrkeys:
            prices[attrkeys[k]] = val * 1_000_000
        elif k in (
            "input_mtok",
            "output_mtok",
            "cache_read_mtok",
            "cache_write_mtok",
            "input_audio_mtok",
        ):
            prices[k] = val
    return PyyModelPrice(**prices)


def get_openrouter_model(model: Chat) -> Optional[dict]:
    try:
        client = model.get_client(model.get_key())
        all_models = client.models.list(timeout=5)
        if not isinstance(all_models, BaseModel):
            return None
        data = all_models.model_dump()
        model_name = _catalog_model_id(
            getattr(model, "model_name", None)
            or model.model_id.removeprefix("openrouter/")
        )
        if isinstance(data, dict) and "data" in data:
            for m in data["data"]:
                if m.get("id") == model_name:
                    pricing = normalize_priceinfo(m.get("pricing", {}))
                    if pricing.is_valid:
                        return {
                            "model_id": m.get("id").split("/", 1)[-1],
                            "namespace": m.get("id").split("/")[0],
                            "pricing": pricing,
                        }
    except Exception as e:
        logger.error(f"Error fetching OpenRouter model data: {e}", exc_info=True)
        return None
    return None


def get_model_data(model_id: str) -> Optional[dict]:
    try:
        model_id = model_id.split("/")[-1]
        info = calc_price(Usage(), model_id)
        if info and hasattr(info, "model_price") and info.model_price is not None:
            pricing = PyyModelPrice().from_modelprice(info.model_price)
            if pricing.is_valid:
                return {
                    "model_id": getattr(info.model, "id", model_id),
                    "namespace": getattr(info.provider, "id", "unknown"),
                    "pricing": pricing,
                }
    except Exception:
        pass
    return None


async def fetch_mime(session: aiohttp.ClientSession, url: str):
    try:
        async with session.head(url, allow_redirects=True) as r:
            if ct := r.headers.get("Content-Type"):
                return ct
        async with session.get(
            url, headers={"Range": "bytes=0-0"}, allow_redirects=True
        ) as r:
            return r.headers.get("Content-Type")
    except Exception:
        return None


async def filter_urls_by_mime(
    urls: List[str], whitelist: Set[str], limit: int
) -> Tuple[Dict[str, str], Dict[str, str]]:
    accepted, rejected = {}, {}
    found = 0
    timeout = aiohttp.ClientTimeout(total=5)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        sem = asyncio.Semaphore(5)

        async def process(url: str):
            nonlocal found
            if found >= limit:
                return
            async with sem:
                mime = await fetch_mime(session, url)
                if not mime:
                    rejected[url] = "no content-type"
                    return
                pure = mime.split(";", 1)[0].strip()
                if pure in whitelist:
                    accepted[url] = pure
                    found += 1
                else:
                    rejected[url] = "mime not allowed"

        tasks = [asyncio.create_task(process(u)) for u in urls]
        for t in asyncio.as_completed(tasks):
            await t
            if found >= limit:
                for x in tasks:
                    if not x.done():
                        x.cancel()
                break
    return accepted, rejected


def extract_urls(text: str) -> list[str]:
    pattern = re.compile(r"(https?://[^\s]+)")
    return pattern.findall(text)


async def prepare_attachments(
    prompt: str, model: Union[Model, Chat]
) -> tuple[(list, str)]:
    idx = 1
    attachments = []
    pure_mimes = set(mime.split(";")[0].strip() for mime in model.attachment_types)
    unique_urls = list(set(extract_urls(prompt)))
    accepted_urls, _ = await filter_urls_by_mime(
        urls=unique_urls, whitelist=pure_mimes, limit=5
    )
    for url in accepted_urls.keys():
        attachments.append(llm.Attachment(url=url))
        prompt = prompt.replace(url, f"<attachment_{idx:04d}>")
        idx += 1
    return attachments, prompt


def extract_responses_uris(responses: list[llm.Response]) -> list:
    logger.info("Processing responses and extracting data URIs (if present)")
    uris = []
    for response in responses:
        if response_dict := response.json():
            for choice in response_dict.get("choices", []):
                logger.info(
                    f"Processing choice with message keys: {list(choice.get('message', {}).keys())}"
                )
                uris.extend(
                    pydash.pluck(
                        choice.get("message", {}).get("images", []), "image_url.url"
                    )
                )
        else:
            logger.warning("response.json() returned falsey value, skipping")
    return uris


def save_responses_uris_as_files(uris: list) -> list[dict]:
    logger.info(f"Found {len(uris)} image URIs to process")
    files = []
    for uri in uris:
        _data = {}
        logger.info(f"Processing URI: {uri[:50]}..." if len(uri) > 50 else uri)
        if uri.startswith("data:"):
            logger.info("URI is a data URI, processing as base64 file")
            try:
                header, b64data = uri.split(",", 1)
                _data["mimetype"] = header.split(";")[0].removeprefix("data:")
                logger.info(f"Extracted MIME type: {_data['mimetype']}")
                file_extension = mimetypes.guess_extension(_data["mimetype"]) or ".bin"
                logger.info(f"Guessed file extension: {file_extension}")
                logger.info("Decoding base64 data")
                content_bytes = base64.b64decode(b64data)
                _data["filesize"] = len(content_bytes)
                logger.info(f"Decoded {len(content_bytes)} bytes")
                timestamp = int(time.time())
                filename = f"{timestamp}{file_extension}"
                _data["filename"] = filename
                www_root = _kv.get("www_root", default=None).unwrap()
                if not www_root:
                    raise ValueError("www_root is not set, cannot save file")
                filepath = os.path.join(www_root, filename)
                logger.info(f"Built filename: {filename}, filepath: {filepath}")
                logger.info(f"Writing file to {filepath}")
                with open(filepath, "wb") as f:
                    f.write(content_bytes)
                _data["filepath"] = filepath
                logger.info(f"Successfully saved file: {filename}")
                files.append(_data)
            except Exception as e:
                logger.error(f"Failed to save image from data URI: {e}")
        else:
            logger.info("URI is not a data URI, skipping")
    return files


def bot_nickname():
    from pyylmao.connector import _get_connection

    connection = _get_connection()
    return connection.get_nickname() if connection is not None else "PYYLMAO"


def bot_nickname_with_prefix(channel: str) -> str:
    nickname = bot_nickname()
    try:
        from pyylmao.adapters.irc import get_current_user_prefix

        prefix = get_current_user_prefix(channel, nickname)
    except Exception:
        prefix = ""
    return f"{prefix}{nickname}"


def mk_system_message(trigger: str) -> str:
    try:
        pyy_model = PyyModel(trigger)
        candidates = model_kv_candidates(
            trigger, pyy_model.get_fqn(), pyy_model.resolved, alias_first=True
        )
    except Exception:
        candidates = model_kv_candidates(trigger, alias_first=True)
    system = None
    for cand in candidates:
        val = _kv.get(["_overrides", cand, "system"], default=None).expect()
        if val is not None:
            system = val
            break
    if system is None:
        system = _kv.get("_overrides._default.system", default="").expect()
    if isinstance(system, list):
        return "\n- ".join([""] + system)
    else:
        return str(system)


def mk_download_link(filename: str) -> Optional[str]:
    base_url = _kv.get("base_url", default="").expect(str)
    if not base_url:
        return filename
    if "{filename}" in base_url:
        return base_url.format(filename=filename)


def get_model_config(model: str) -> Tuple[Optional[str], Dict[str, Any]]:
    try:
        pyy_model = PyyModel(model)
        candidates = model_kv_candidates(
            model, pyy_model.get_fqn(), pyy_model.resolved, alias_first=True
        )
    except Exception:
        candidates = model_kv_candidates(model, alias_first=True)
    default = _kv.get("_overrides._default", default={}).expect()
    model_config = {}
    for cand in candidates:
        val = _kv.get(["_overrides", cand], default=None).expect()
        if val:
            model_config = val
            break
    system = model_config.get("system", default.get("system"))
    hyperparams = {
        **default.get("options", {}),
        **model_config.get("options", {}),
    }
    return system, hyperparams


def parse_args(args: list) -> Tuple[bool, str, str, Dict[str, Any]]:
    tool_prefix = _kv.get("tools.prefix", default="@@").unwrap()
    is_explicit: bool = bool(args[0] and args[0].startswith(tool_prefix))
    model: str = args[1]
    params_str: str = (args[2] or "").strip()
    prompt: str = args[3]
    system, hyperparams = get_model_config(model)

    def set_nested_param(d: dict, key_path: str, value: Any):
        parts = key_path.split(".")
        current = d
        for part in parts[:-1]:
            current = current.setdefault(part, {})
        current[parts[-1]] = value

    def parse_param_value(value_str: str) -> Any:
        if value_str.startswith('"') and value_str.endswith('"'):
            value_str = value_str[1:-1]
            value_str = value_str.replace('\\"', '"').replace("\\\\", "\\")
        try:
            return json.loads(value_str)
        except (json.JSONDecodeError, TypeError):
            try:
                return ast.literal_eval(value_str)
            except (ValueError, SyntaxError):
                return value_str

    if params_str:
        token_pattern = r'\+[\w.]+|[\w.]+="(?:[^"\\]|\\.)*"|[\w.]+=[^\s]+'
        for arg in re.findall(token_pattern, params_str):
            if arg.startswith("+"):
                set_nested_param(hyperparams, arg[1:], True)
                continue
            key, value_str = arg.split("=", 1)
            set_nested_param(hyperparams, key, parse_param_value(value_str))
    if system is not None:
        hyperparams["system"] = system
    return is_explicit, model, prompt, hyperparams


def pop_expect(d: dict, key: str, default: Optional[T], expect: Type[T]) -> Optional[T]:
    pattern = re.compile(key)
    result = default
    for name in list(d):
        if pattern.match(name):
            value = d.pop(name)
            if isinstance(value, expect):
                result = value
    return result
