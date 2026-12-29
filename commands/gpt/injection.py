"""Queue follow-up IRC messages for a live tool chain."""

import datetime
import threading

from pyylmao import runner

from .common import PyyChatMsg, _tz, bot_nickname_with_prefix


def model_state_keys(arg_model, model) -> list[str]:
    return list(
        dict.fromkeys((arg_model, model.trigger, model.resolved, model.get_fqn()))
    )


def owner_id(nickname: str) -> str:
    return nickname.strip().lower()


def _sessions():
    for task in list(runner.running_tasks.values()):
        session = task.get("gpt_tool_injection")
        if session is not None:
            yield task, session


def _is_live(task, session):
    return session["active"] and runner.running_tasks.get(task["id"]) is task


def active_session_for(keys: list[str], nickname: str) -> str | None:
    for task, session in _sessions():
        with session["lock"]:
            if (
                _is_live(task, session)
                and session["owner_id"] == owner_id(nickname)
                and session["keys"].intersection(keys)
            ):
                return session["session_id"]
    return None


def set_active(keys: list[str], session_id: str, nickname: str) -> bool:
    for task in list(runner.running_tasks.values()):
        if task.get("thread_id") == threading.get_ident():
            task["gpt_tool_injection"] = {
                "active": True,
                "session_id": session_id,
                "keys": frozenset(keys),
                "owner_id": owner_id(nickname),
                "queue": [],
                "lock": threading.Lock(),
            }
            return True
    return False


def clear_active(session_id: str):
    for task, session in _sessions():
        if session["session_id"] == session_id:
            with session["lock"]:
                session["active"] = False
                session["queue"].clear()
            task.pop("gpt_tool_injection", None)


def enqueue(session_id: str, message: PyyChatMsg) -> bool:
    for task, session in _sessions():
        if session["session_id"] == session_id:
            with session["lock"]:
                if _is_live(task, session):
                    session["queue"].append(dict(message))
                    return True
    return False


def pop_messages(session_id: str, *, close_if_empty: bool = False) -> list[dict]:
    for _, session in _sessions():
        if session["session_id"] == session_id:
            with session["lock"]:
                queued = session["queue"]
                session["queue"] = []
                if close_if_empty and not queued:
                    session["active"] = False
                return queued
    return []


def format_messages(messages: list[dict]) -> str:
    if not messages:
        return ""
    lines = [
        "Additional IRC messages were sent to this same model while you were "
        "using tools. Incorporate them now:"
    ]
    for message in messages:
        time_str = datetime.datetime.fromtimestamp(message["ts"], tz=_tz).strftime(
            "%H:%M"
        )
        lines.append(f"NEW injected message from {message['channel']}:")
        user_role = message.get("user_role")
        if user_role is not None:
            lines.append(f"ROLE: {user_role}")
        lines.append(
            f"{time_str} <{message['prefix'] or ' '}{message['nickname']}> {message['message']}"
        )
    lines.extend(
        [
            "}",
            f"Your nickname: {bot_nickname_with_prefix(messages[-1]['channel'])}",
            "Your response (message only, do not include nickname):\n",
        ]
    )
    return "\n".join(lines)
