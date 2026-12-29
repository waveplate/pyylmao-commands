"""Tool discovery, per-invocation state, and built-in artifact tools."""

import inspect
import logging
import random
import time
from typing import Any

import llm
from pyylmao.acl import acl_manager
from pyylmao.config import BASE_DIR
from pyylmao.kv.backends.sqlite import KvContext
from pyylmao.llm_usage import current_scope, parse_duration

from .common import irc_print, mk_download_link
from .media import IMAGE_TYPES, attachment_error
from .tool_decisions import expand_tool_names, select_tools_for_prompt

logger = logging.getLogger(__name__)
TOOL_OUTPUT_TOO_LARGE_MESSAGE = (
    "Too much data was returned. The tool response size limit is {max_bytes} bytes. "
    "Reminder: huge tool responses incur a cost."
)
PERSIST_STATE_KEY = "tools.persist_state"
DEFAULT_PERSIST_SECONDS = 300.0
CALL_MARKERS = [
    chr(0x2800 + mask)
    for mask in range(256)
    if (mask & 0x09) and (mask & 0x12) and (mask & 0x24) and (mask & 0xC0)
]


def get_tools_persist_seconds(default: float = DEFAULT_PERSIST_SECONDS) -> float:
    value = KvContext("commands.gpt").get("tools.persist", default=default).expect()
    if value is None or value is False:
        return 0.0
    if value is True:
        return float(default)
    return max(0.0, parse_duration(value, float(default)))


def _persist_owner_key(owner_id=None) -> str:
    return (owner_id or "_global").strip().lower()


def record_tool_used(tool_name: str, owner_id=None) -> None:
    if tool_name in ("list_available_tools", "enable_tools"):
        return
    persist_seconds = get_tools_persist_seconds()
    if persist_seconds <= 0:
        return
    now = time.time()
    kv = KvContext("commands.gpt")
    state = kv.get(PERSIST_STATE_KEY, default={}).expect(dict)
    state.setdefault(_persist_owner_key(owner_id), {})[tool_name] = now
    cutoff = now - persist_seconds - 60
    for owner, bucket in list(state.items()):
        recent = [
            (name, timestamp)
            for name, timestamp in bucket.items()
            if timestamp >= cutoff
        ]
        if recent:
            state[owner] = dict(
                sorted(recent, key=lambda item: item[1], reverse=True)[:100]
            )
        else:
            del state[owner]
    kv.set(PERSIST_STATE_KEY, state).expect()


def get_persisted_tool_names(owner_id=None) -> list[str]:
    persist_seconds = get_tools_persist_seconds()
    if persist_seconds <= 0:
        return []
    state = KvContext("commands.gpt").get(PERSIST_STATE_KEY, default={}).expect(dict)
    now = time.time()
    owner = _persist_owner_key(owner_id)
    owners = (owner, "_global") if owner != "_global" else (owner,)
    names = [
        name
        for key in owners
        for name, timestamp in state.get(key, {}).items()
        if 0 <= now - timestamp <= persist_seconds
    ]
    return list(dict.fromkeys(names))


def get_persisted_tools(owner_id=None, all_tools=None, current_names=None, user=None):
    if all_tools is None:
        all_tools = get_all_command_tools()
    current = set(current_names or ())
    tools = {}
    for name in get_persisted_tool_names(owner_id):
        tool = all_tools.get(name)
        if (
            isinstance(tool, llm.Tool)
            and tool.name not in current
            and acl_manager.is_allowed(user, tool.name, default_allow=True)
        ):
            tools[tool.name] = tool
    return list(tools.values())


async def prepare_tools(session, event, prompt, tool_list="", *, debug=False):
    """Combine authorized default, explicit, persisted and selected tools."""
    user = acl_manager.authenticate_irc(event.nickname, event.username, event.hostname)
    current_scope().user = user
    session.user = user
    command_tools = get_tools_by_command()
    registry = {
        name: tool for tools in command_tools.values() for name, tool in tools.items()
    }
    builtins = {
        function.__name__: llm.Tool.function(function)
        for function in (
            save_artifact, read_artifact, view_image,
            session.list_available_tools, session.enable_tools,
        )
    }
    available = {**registry, **builtins}
    configured = (
        KvContext("commands.gpt").get("tools.decision_tools_defaults", default=[]).expect(list)
    )
    candidates = list(expand_tool_names(configured, available, command_tools).values())
    if tool_list:
        candidates.extend(
            available[name]
            for name in map(str.strip, tool_list.split(","))
            if name in available
        )
    tools = {
        tool.name: tool
        for tool in candidates
        if isinstance(tool, llm.Tool)
        and acl_manager.is_allowed(user, tool.name, default_allow=True)
    }
    tools.update(
        (tool.name, tool)
        for tool in get_persisted_tools(session.owner_id, registry, tools, user=user)
    )
    selected = await select_tools_for_prompt(
        prompt,
        available,
        command_tools=command_tools,
        user=user,
        enabled_tools=tools.values(),
        debug=debug,
    )
    tools.update((tool.name, tool) for tool in selected)
    session.current_tools_list = list(tools.values())
    return session.current_tools_list


class ToolSession:
    def __init__(self, user=None, tools=None, owner_id=None):
        self.initiated = {}
        self.completed = {}
        self.bytes = {}
        self.start_times = {}
        self.first_time = None
        self.start = time.time()
        self.interval = 20
        self.user = user
        self.current_tools_list = tools if tools is not None else []
        self.tool_call_count = 0
        self.owner_id = _persist_owner_key(owner_id)

    def list_available_tools(self) -> str:
        enabled = {tool.name for tool in self.current_tools_list}
        descriptions = {}
        for tool in get_all_command_tools(expand_toolboxes=False).values():
            if not isinstance(tool, llm.Tool) or tool.name in enabled:
                continue
            if tool.name in ("list_available_tools", "enable_tools"):
                continue
            if not acl_manager.is_allowed(self.user, tool.name, default_allow=True):
                continue
            description = (tool.description or "").strip()
            if description:
                descriptions[tool.name] = description.splitlines()[0].strip()
        return (
            "\n\n".join(
                f"Tool: {name}\nDescription: {description}"
                for name, description in descriptions.items()
            )
            or "No matching tools found."
        )

    def enable_tools(self, tool_names: list[str]) -> str:
        registry = get_all_command_tools()
        enabled = []
        failed = []
        current = {tool.name for tool in self.current_tools_list}
        for name in tool_names:
            tool = registry.get(name)
            if tool is None:
                failed.append(f"{name} (tool not found)")
            elif not isinstance(tool, llm.Tool):
                failed.append(f"{name} (cannot enable a toolbox class directly)")
            elif not acl_manager.is_allowed(self.user, tool.name, default_allow=True):
                failed.append(f"{name} (permission denied)")
            elif tool.name in current:
                enabled.append(f"{name} (already enabled)")
            else:
                self.current_tools_list.append(tool)
                current.add(tool.name)
                enabled.append(name)
        result = []
        if enabled:
            result.append(f"Successfully enabled tools: {', '.join(enabled)}")
        if failed:
            result.append(f"Failed to enable tools: {', '.join(failed)}")
        return "\n".join(result)

    def should_cancel(self) -> str | None:
        if self.first_time is None:
            self.first_time = time.time()
        config = get_tools_config()
        if config["cancel"]:
            return "user intervention"
        for name, value in (
            ("max_chain", sum(self.initiated.values())),
            ("max_bytes", sum(self.bytes.values())),
            ("max_time", time.time() - self.first_time),
        ):
            limit = config[name]
            if limit > 0 and value >= limit:
                return f"{name} {limit} reached"
        return None

    def print_stats(self, current_time):
        stats = []
        for tool in self.initiated.keys() | self.completed.keys():
            completed = self.completed.get(tool, 0)
            in_progress = self.initiated.get(tool, 0) - completed
            text = f"\x02{tool}\x02: "
            if in_progress:
                text += f"\x1f{in_progress}\x1f in progress ● "
            text += f"\x1f{completed}\x1f completed ● "
            text += f"\x1f{self.bytes.get(tool, 0) // 1024}\x1f KB analyzed"
            stats.append(text)
        if stats and _tool_log_enabled("stats"):
            irc_print(" | ".join(stats), colour="59")
        self.start = current_time

    def elapsed_for_call(self, tool_call) -> float | None:
        started = self.start_times.pop(tool_call.tool_call_id, None)
        return time.time() - started if started is not None else None

    def before_call(self, tool: llm.Tool | None, tool_call: llm.ToolCall):
        if tool is None:
            return
        scope = current_scope()
        reason = scope.budget.limit_reason() if scope and scope.budget else None
        reason = reason or self.should_cancel()
        if reason:
            irc_print(f"Tool calls cancelled: {reason}", colour="04")
            raise llm.CancelToolCall(reason)
        if tool_call.tool_call_id is not None:
            self.start_times[tool_call.tool_call_id] = time.time()
        if _tool_log_enabled("call"):
            irc_print(f"called {tool.name}", colour="14")
        if _tool_log_enabled("args"):
            self._print_arguments(tool.name, tool_call.arguments)
        self.initiated[tool.name] = self.initiated.get(tool.name, 0) + 1

    def _print_arguments(self, name, arguments):
        color = 30 + self.tool_call_count % 70
        self.tool_call_count += 1
        items = []
        for key, value in arguments.items():
            text = str(value).replace("\n", " | ")
            if len(text) > 50:
                text = f"{text[:50]} ... (+{len(text) - 50} chars)"
            items.append((key, text))
        items.sort(key=lambda item: len(item[0] + item[1]))
        args = " ".join(f'{key}="\x0393{value}\x0391"' for key, value in items)
        marker = random.choice(CALL_MARKERS)
        irc_print(f"\x03{color:02d}{marker}\x0391 \x0393{name}\x0391 {args}\x0f")

    def after_call(
        self, tool: llm.Tool, tool_call: llm.ToolCall, tool_result: llm.ToolResult
    ):
        self.completed[tool.name] = self.completed.get(tool.name, 0) + 1
        elapsed = self.elapsed_for_call(tool_call)
        output_bytes = _bytes_len(tool_result.output)
        max_bytes = get_tools_config()["max_bytes"]
        bytes_so_far = sum(self.bytes.values())
        if max_bytes > 0 and bytes_so_far + output_bytes >= max_bytes:
            logger.warning(
                "Discarded oversized tool result from %s (%d bytes returned; limit %d)",
                tool.name,
                output_bytes,
                max_bytes,
            )
            tool_result.output = TOOL_OUTPUT_TOO_LARGE_MESSAGE.format(
                max_bytes=max_bytes
            )
            tool_result.attachments = []
            output_bytes = _bytes_len(tool_result.output)
        self.bytes[tool.name] = self.bytes.get(tool.name, 0) + output_bytes
        try:
            record_tool_used(tool.name, owner_id=self.owner_id)
        except Exception:
            logger.exception("Could not persist tool use for %s", tool.name)
        if _tool_log_enabled("result"):
            logger.info("Tool result %s:\n%s", tool.name, tool_result.output)
        if _tool_log_enabled("timing"):
            timing = f" in {elapsed:.3f}s" if elapsed is not None else ""
            irc_print(
                f"{tool.name} completed{timing} • {output_bytes} bytes ({output_bytes / 1024:.1f} KB)",
                colour="46",
            )
        now = time.time()
        if now - self.start >= self.interval:
            self.print_stats(now)


def _tool_log_enabled(name: str) -> bool:
    return (
        KvContext("commands.gpt")
        .get(f"tools.log.{name}", default=(name == "args"))
        .expect(bool)
    )


def get_tools_config() -> dict:
    kv = KvContext("commands.gpt")
    return {
        "cancel": kv.get("tools.cancel", default=False).expect(bool),
        "max_chain": kv.get("tools.max_chain", default=32).expect(int),
        "max_bytes": kv.get("tools.max_bytes", default=256000).expect(int),
        "max_time": kv.get("tools.max_time", default=0).expect(int),
        "loggingh": kv.get("tools.loggingh", default=True).expect(bool),
    }


def get_invocation_limits() -> dict:
    kv = KvContext("commands.gpt")
    return {
        "max_tokens": kv.get("tools.max_tokens", default=8192).expect(),
        "max_input": kv.get("tools.max_input", default=262144).expect(),
        "max_completion": kv.get("tools.max_completion", default=32768).expect(),
        "max_spend": kv.get("tools.max_spend", default=1.0).expect(),
    }


def _bytes_len(output: Any) -> int:
    if output is None:
        return 0
    if isinstance(output, bytes):
        return len(output)
    return len(str(output).encode("utf-8"))


def read_artifact(filename):
    """Read the text of a saved artifact by basename."""
    filepath = BASE_DIR / "www" / filename.split("/")[-1]
    return filepath.read_text()


def save_artifact(filename, contents):
    """Save text under a basename and post its download link to IRC. An existing name is replaced."""
    filename = filename.split("/")[-1]
    (BASE_DIR / "www" / filename).write_text(contents)
    download_link = mk_download_link(filename)
    print(f"\x0359━━\x0300☛\x1d\x0383 \x1f\x02New artifact:\x02\x1f {download_link}")
    return "success"


def view_image(url: str):
    """Attach a JPEG, PNG, GIF, WebP, or ICO from a URL, data URL, or saved artifact basename."""
    url = url.strip().strip("'\"")
    if not url:
        raise ValueError("view_image: empty URL")
    if url.startswith(("http://", "https://", "data:")):
        attachment = llm.Attachment(url=url)
        source = "this URL"
    else:
        source = url.split("/")[-1]
        path = BASE_DIR / "www" / source
        if not path.is_file():
            raise FileNotFoundError(source)
        attachment = llm.Attachment(path=str(path))
    error = attachment_error(attachment, IMAGE_TYPES)
    if error:
        return f"Error: view_image cannot attach {source}: {error} Use a JPEG, PNG, GIF, WebP, or ICO image."
    return llm.ToolOutput(output=f"Attached image: {source}", attachments=[attachment])


def instantiate_toolbox(toolbox, event=None, args=None):
    context = {
        "event": event,
        "args": args or [],
        "channel": event.channel if event else "",
        "nickname": event.nickname if event else "",
        "logger": logging.getLogger(toolbox.__name__),
    }
    parameters = inspect.signature(toolbox.__init__).parameters
    positional = [
        context[name]
        for name, parameter in parameters.items()
        if name in context and parameter.kind == inspect.Parameter.POSITIONAL_ONLY
    ]
    kwargs = {
        name: value
        for name, value in context.items()
        if name in parameters
        and parameters[name].kind
        in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    }
    try:
        return toolbox(*positional, **kwargs)
    except Exception:
        logger.exception("Failed to instantiate toolbox %s", toolbox.__name__)
        return None


def get_tools_by_command(*, expand_toolboxes: bool = True) -> dict:
    """Collect each command's registered tools, including expanded toolbox methods."""
    from pyylmao.loader import commands, commands_needing_reload, load_commands

    stale = commands_needing_reload()
    if stale:
        load_commands(stale)
    command_tools = {}

    def register(tool_or_function, name=None):
        if inspect.isclass(tool_or_function) and issubclass(
            tool_or_function, llm.Toolbox
        ):
            if name:
                tools[name] = tool_or_function
            if expand_toolboxes:
                instance = instantiate_toolbox(tool_or_function)
                if instance is not None:
                    tools.update((tool.name, tool) for tool in instance.tools())
        elif isinstance(tool_or_function, llm.Tool):
            tools[name or tool_or_function.name] = tool_or_function
        elif callable(tool_or_function):
            tool = llm.Tool.function(tool_or_function, name=name)
            tools[tool.name] = tool

    for command_name, command in list(commands.items()):
        tools = {}
        register_tools = getattr(command.module, "register_tools", None)
        if register_tools is not None:
            try:
                register_tools(register)
            except Exception:
                logger.exception(
                    "Error registering tools from command %s", command_name
                )
        command_tools[command_name] = tools
    return command_tools


def get_all_command_tools(*, expand_toolboxes: bool = True) -> dict:
    return {
        name: tool
        for tools in get_tools_by_command(expand_toolboxes=expand_toolboxes).values()
        for name, tool in tools.items()
    }
