pattern = r'none'
"""LLM tools for the SQLite chat archive."""
import datetime
import re
import sqlite3
from collections import deque
from typing import Any, Dict, List, Optional, Tuple
import llm
from pyylmao.chat_history import ChatHistoryStore, ChatMessage, get_chat_history_path, get_chat_history_store

def _is_clean(text: Any) -> bool:
    if not isinstance(text, str):
        return True
    return all(c.isprintable() or c in "\t\n\r" for c in text)

def _spam_key(entry: dict) -> str:
    ident = entry.get("identity") or entry.get("ident") or ""
    nick = entry.get("nick") or ""
    if ident and isinstance(ident, str) and ident.strip():
        return f"id:{ident.strip().lower()}"
    return f"nick:{str(nick or '').lower()}"

class ChatHistoryTools(llm.Toolbox):
    name = "Chat History Tools"
    regexes = [r"history", r"chat", r"log", r"remember", r"context", r"surrounding", r"lore", r"thread"]
    def __init__(self):
        self._history = get_chat_history_store()
        super().__init__()
    @staticmethod
    def _format_entry(entry: dict, channel: str, include_timestamp: bool = False) -> Optional[str]:
        if not isinstance(entry, dict):
            return None
        nick = entry.get("nick", "")
        real_nick = entry.get("real_nick") or entry.get("real_nickname") or ""
        message = entry.get("message", "")
        event_type = entry.get("event_type", "pubmsg")
        time_str = ""
        if include_timestamp:
            try:
                time_str = datetime.datetime.fromtimestamp(entry.get("ts", 0)).strftime("%H:%M ")
            except Exception:
                time_str = "00:00 "
        nick_display = f"{nick} ({real_nick})" if real_nick and real_nick != nick else nick
        if event_type == "pubmsg":
            if not nick or not message:
                return None
            prefix = entry.get("prefix") or ""
            return f"{time_str}<{prefix}{nick_display}> {message}"
        if event_type == "join":
            return f"{time_str}-!- {nick_display} [{entry.get('user') or 'unknown'}@{entry.get('host') or 'unknown'}] has joined {message or channel}"
        if event_type == "part":
            reason = f" [{message}]" if message else ""
            return f"{time_str}-!- {nick_display} [{entry.get('user') or 'unknown'}@{entry.get('host') or 'unknown'}] has left {channel}{reason}"
        if event_type == "quit":
            reason = f" [{message}]" if message else ""
            return f"{time_str}-!- {nick_display} [{entry.get('user') or 'unknown'}@{entry.get('host') or 'unknown'}] has quit{reason}"
        if event_type == "kick":
            reason = f" [{message}]" if message else ""
            return f"{time_str}-!- {entry.get('target','someone')} was kicked from {channel} by {nick_display}{reason}"
        if event_type == "nick":
            return f"{time_str}-!- {nick} is now known as {message}"
        if event_type == "topic":
            return f"{time_str}-!- {nick_display} changed the topic of {channel} to: {message}"
        if event_type == "mode":
            return f"{time_str}-!- mode/{channel} [{message}] by {nick_display}"
        if not nick or not message:
            return None
        return f"{time_str}<{nick_display}> {message}"
    def _fetch_window_by_id(self, channel: str, center_id: int, before: int, after: int):
        ro_uri = f"file:{self._history.path}?mode=ro"
        conn = sqlite3.connect(ro_uri, uri=True, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            cur = conn.cursor()
            cur.execute("SELECT * FROM chat_messages WHERE channel = ? COLLATE NOCASE AND id BETWEEN ? AND ? ORDER BY id ASC", (channel, center_id - before, center_id + after))
            rows = [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()
        out = []
        for r in rows:
            out.append({"id": r.get("id"), "ts": r.get("ts", 0), "nick": r.get("nickname",""), "real_nick": r.get("nickname",""), "real_nickname": r.get("nickname",""), "identity": r.get("identity",""), "user": r.get("username",""), "host": r.get("hostname",""), "message": r.get("message",""), "event_type": r.get("event_type","pubmsg"), "role": r.get("role","user"), "prefix": r.get("prefix",""), "target": r.get("target","")})
        return out
    def search_chat_history(self, channel: str, queries: Optional[List[Dict[str, str]]] = None, max_results: int = 2000, raw_limit: int = 30000, pubmsg_only: bool = True, count_only: bool = False, newest_first: bool = False, include_bot: bool = False, include_control_chars: bool = False, filter_spam: bool = False, spam_max: int = 10, spam_window: int = 20, spam_cooldown: int = 30, include_timestamp: bool = False) -> str:
        """Search a channel with case-insensitive regexes by message field.

        Use AND within a query map and OR across maps. Nickname matches the
        canonical identity when known. Use real_nickname for the raw IRC nick.
        raw_limit applies before filters. max_results caps output at 2000.
        include_bot also restores chat lines beginning with ! or @.
        """
        if queries:
            aliases = {"nickname","nick","identity","ident","real_nickname","real_nick","username","user","hostname","host","message","msg","text","event_type","type","role","prefix","target"}
            for query in queries:
                if not isinstance(query, dict):
                    return "Error: Each item in 'queries' must be a dictionary"
                for field, pattern in query.items():
                    if field.lower() not in aliases:
                        return f"Error: Unknown search field '{field}'"
                    try:
                        re.compile(pattern, re.IGNORECASE)
                    except re.error as error:
                        return f"Error: Invalid regex pattern '{pattern}': {error}"
        if filter_spam:
            try:
                spam_max = int(spam_max); spam_window = int(spam_window); spam_cooldown = int(spam_cooldown)
            except Exception:
                return "Error: spam_max, spam_window and spam_cooldown must be integers"
            if spam_max < 2 or spam_max > 1000:
                return "Error: spam_max must be between 2 and 1000"
            if spam_window < 1 or spam_window > 3600:
                return "Error: spam_window must be between 1 and 3600 seconds"
            if spam_cooldown < 1 or spam_cooldown > 3600:
                return "Error: spam_cooldown must be between 1 and 3600 seconds"
        try:
            max_results = max(1, min(int(max_results), 2000))
        except Exception:
            return "Error: max_results must be an integer"
        try:
            raw_limit = max(1, min(int(raw_limit), 100000))
        except Exception:
            return "Error: raw_limit must be an integer"
        if raw_limit < max_results:
            raw_limit = max_results
        def _new_spam_state():
            return [deque(), False, None]
        def _check_spam(entry: dict, spam_state: dict) -> bool:
            event_type = entry.get("event_type", "pubmsg")
            if event_type != "pubmsg":
                return False
            try:
                ts = float(entry.get("ts", 0) or 0)
            except Exception:
                ts = 0.0
            key = _spam_key(entry)
            st = spam_state.get(key)
            if st is None:
                st = _new_spam_state(); spam_state[key] = st
            window, muted, last_ts = st
            if muted:
                if last_ts is not None and ts - last_ts >= spam_cooldown:
                    st[1] = False; window.clear()
                else:
                    st[2] = ts; return True
            while window and window[0] <= ts - spam_window:
                window.popleft()
            window.append(ts); st[2] = ts
            if len(window) > spam_max:
                st[1] = True; return True
            return False
        def _passes_basic_filters(entry: dict) -> bool:
            nick = entry.get("nick"); message = entry.get("message", "")
            if not include_control_chars:
                if not _is_clean(nick) or not _is_clean(message):
                    return False
            role = entry.get("role", "user"); event_type = entry.get("event_type", "pubmsg")
            if pubmsg_only and event_type != "pubmsg":
                return False
            if not include_bot:
                if role in ("bot", "assistant"):
                    return False
                if event_type == "pubmsg" and isinstance(message, str) and message.startswith(("!", "@")):
                    return False
            return True
        if count_only:
            if not queries:
                if include_bot and include_control_chars and not filter_spam and not pubmsg_only:
                    total = self._history.count(channel=channel)
                    return f"Total messages in {channel}: {total:,}"
                count = 0; spam_state: Dict[str, list] = {}
                msgs = list(self._history.recent(channel, limit=raw_limit, chronological=True))
                for message in msgs:
                    entry = message.as_dict(legacy_names=True)
                    if not _passes_basic_filters(entry):
                        continue
                    if filter_spam and _check_spam(entry, spam_state):
                        continue
                    count += 1
                print(f"\x0314counted {count} lines from SQLite chat history (last {raw_limit} raw)")
                return f"Found {count:,} messages in {channel} (last {raw_limit} raw)"
            count = 0; last_key = None
            raw_candidates = list(self._history.search_regex(channel, queries, limit=raw_limit))
            if filter_spam:
                raw_candidates.sort(key=lambda c: (c.as_dict(legacy_names=True).get("ts", 0), c.as_dict(legacy_names=True).get("id") or 0))
            spam_state = {}
            for candidate in raw_candidates:
                entry = candidate.as_dict(legacy_names=True)
                nick = entry.get("nick"); message = entry.get("message", "")
                if not _passes_basic_filters(entry):
                    continue
                key = (str(nick or ""), str(message or ""))
                if key == last_key:
                    continue
                last_key = key
                if filter_spam and _check_spam(entry, spam_state):
                    continue
                count += 1
            print(f"\x0314counted {count} matches from SQLite chat history (last {raw_limit} raw)")
            return f"Found {count:,} matching messages in {channel} (last {raw_limit} raw)"
        if queries:
            candidates = self._history.search_regex(channel, queries, limit=raw_limit)
        else:
            candidates = list(self._history.recent(channel, limit=raw_limit, chronological=False))
        if not candidates:
            return f"Chat history for {channel} is currently empty"
        if filter_spam:
            try:
                scored: List[Tuple[Any, Any, Any]] = []
                for cand in candidates:
                    e = cand.as_dict(legacy_names=True)
                    scored.append((e.get("ts", 0), e.get("id") or 0, cand))
                scored.sort(key=lambda item: (item[0], item[1]))
                ordered = [item[2] for item in scored]
            except Exception:
                ordered = list(candidates)
            spam_state = {}; kept_all: List[Tuple[Any, Any, str]] = []; last_key = None
            for candidate in ordered:
                entry = candidate.as_dict(legacy_names=True)
                if not _passes_basic_filters(entry):
                    continue
                nick = entry.get("nick"); message = entry.get("message", "")
                key = (str(nick or ""), str(message or ""))
                if key == last_key:
                    continue
                last_key = key
                if _check_spam(entry, spam_state):
                    continue
                formatted = self._format_entry(entry, channel, include_timestamp)
                if formatted is not None:
                    kept_all.append((entry.get("ts", 0), entry.get("id") or 0, formatted))
            if len(kept_all) > max_results:
                kept_all = kept_all[-max_results:]
            if newest_first:
                kept_all.sort(key=lambda item: (item[0], item[1]), reverse=True)
            formatted_lines = [item[2] for item in kept_all]
            print(f"\x0314matched {len(formatted_lines)} lines from SQLite chat history (spam-filtered, {len(candidates)} raw)")
            if not formatted_lines:
                return f"Chat history for {channel} is currently empty (all filtered)"
            return "\n".join(formatted_lines)
        formatted_entries = []; last_key = None
        for candidate in candidates:
            if len(formatted_entries) >= max_results:
                break
            entry = candidate.as_dict(legacy_names=True)
            if not _passes_basic_filters(entry):
                continue
            nick = entry.get("nick"); message = entry.get("message", "")
            key = (str(nick or ""), str(message or ""))
            if key == last_key:
                continue
            last_key = key
            formatted = self._format_entry(entry, channel, include_timestamp)
            if formatted is not None:
                formatted_entries.append((entry.get("ts", 0), entry.get("id") or 0, formatted))
        if not newest_first:
            formatted_entries.sort(key=lambda item: (item[0], item[1]))
        else:
            formatted_entries.sort(key=lambda item: (item[0], item[1]), reverse=True)
        formatted_lines = [item[2] for item in formatted_entries]
        print(f"\x0314matched {len(formatted_lines)} lines from SQLite chat history ({len(candidates)} raw)")
        if not formatted_lines:
            return f"Chat history for {channel} is currently empty (all filtered)"
        return "\n".join(formatted_lines)
    def get_chat_history(self, channel: str, max_lines: int = 2000, raw_limit: int = 30000, pubmsg_only: bool = True, include_bot: bool = False, include_control_chars: bool = False, filter_spam: bool = False, spam_max: int = 10, spam_window: int = 20, spam_cooldown: int = 30, include_timestamp: bool = False) -> str:
        """Read recent channel messages in chronological order, capped at 2000 after filtering."""
        return self.search_chat_history(channel=channel, queries=None, max_results=max_lines, raw_limit=raw_limit, pubmsg_only=pubmsg_only, include_bot=include_bot, newest_first=False, include_control_chars=include_control_chars, filter_spam=filter_spam, spam_max=spam_max, spam_window=spam_window, spam_cooldown=spam_cooldown, include_timestamp=include_timestamp)
    def get_message_context(self, channel: str, message_id: int, before: int = 10, after: int = 10, pubmsg_only: bool = False, include_bot: bool = True, include_timestamp: bool = False) -> str:
        """Read a channel window around an integer database row ID such as a search_with_context hit.

        before and after are row ID offsets. The target is marked with >>>.
        """
        try:
            message_id = int(message_id)
        except Exception:
            return "Error: message_id must be an integer"
        before = max(0, min(int(before), 2000))
        after = max(0, min(int(after), 2000))
        try:
            rows = self._fetch_window_by_id(channel, message_id, before, after)
        except Exception as error:
            return f"Error fetching context: {error}"
        if not rows:
            return f"No context found for id {message_id} in {channel}"
        lines = []
        for e in rows:
            if pubmsg_only and e.get("event_type") != "pubmsg":
                continue
            if not include_bot:
                if e.get("role") in ("bot", "assistant"):
                    continue
                m = e.get("message", "")
                if isinstance(m, str) and m.startswith(("!", "@")):
                    continue
            formatted = self._format_entry(e, channel, include_timestamp)
            if formatted is None:
                continue
            marker = ">>> " if e.get("id") == message_id else "    "
            idtag = f"[{e.get('id')}] "
            lines.append(f"{marker}{idtag}{formatted}")
            if len(lines) >= 2000:
                break
        if not lines:
            return f"No context found for id {message_id} in {channel} (all filtered)"
        return "\n".join(lines)
    def search_with_context(self, channel: str, queries: List[Dict[str, str]], before: int = 8, after: int = 8, max_matches: int = 5, raw_limit: int = 30000, pubmsg_only: bool = False, include_bot: bool = True, include_timestamp: bool = False, merge_overlap: bool = True) -> str:
        """Find recent regex matches with surrounding channel messages and row IDs.

        Queries use case-insensitive field maps, AND within a map and OR across
        maps. before and after are row ID offsets. Hits are marked with >>>.
        """
        if not queries or not isinstance(queries, list):
            return "Error: queries must be a non-empty list of dicts"
        before = max(0, min(int(before), 2000))
        after = max(0, min(int(after), 2000))
        max_matches = max(1, min(int(max_matches), 2000))
        try:
            candidates = list(self._history.search_regex(channel, queries, limit=raw_limit))
        except Exception as error:
            return f"Error searching: {error}"
        if not candidates:
            return f"No matches in {channel} for {queries}"
        scored = []
        for c in candidates:
            e = c.as_dict(legacy_names=True)
            scored.append((e.get("ts", 0), e.get("id") or 0, e))
        scored.sort(key=lambda x: (x[0], x[1]))
        scored = scored[-max_matches:]
        blocks = []; seen_ranges = []; total_lines = 0
        for _, mid, me in scored:
            rows = self._fetch_window_by_id(channel, mid, before, after)
            rng = (mid - before, mid + after)
            seen_ranges.append(rng)
            lines = []
            for e in rows:
                if pubmsg_only and e.get("event_type") != "pubmsg":
                    continue
                if not include_bot:
                    if e.get("role") in ("bot", "assistant"):
                        continue
                    m = e.get("message", "")
                    if isinstance(m, str) and m.startswith(("!", "@")):
                        continue
                formatted = self._format_entry(e, channel, include_timestamp)
                if formatted is None:
                    continue
                marker = ">>> " if e.get("id") == mid else "    "
                lines.append(f"{marker}[{e.get('id')}] {formatted}")
                if total_lines + len(lines) >= 2000:
                    break
            try:
                mtxt = str(me.get("message", ""))[:120]
            except Exception:
                mtxt = ""
            header = f"=== match id={mid} nick={me.get('nick','?')} :: {mtxt} ==="
            blocks.append(header + "\n" + ("\n".join(lines) if lines else "(all filtered)"))
            total_lines += len(lines)
            if total_lines >= 2000:
                break
        sep = "\n\n--- ... ---\n\n" if not merge_overlap else "\n\n"
        result = sep.join(blocks)
        print(f"\x0314matched {len(blocks)} hits with context from SQLite chat history")
        return result
    def query_chat_history_sql(self, query: str, max_results: int = 2000) -> str:
        """Query the SQLite chat archive with read-only SQL.

        Use chat_messages with id, ts (Unix seconds), channel, nickname, identity,
        message, event_type, and msg_id. chat_invocations records bot invocation
        message IDs. Use channel COLLATE NOCASE and ORDER BY ts, id for channel
        chronology. Results are capped at 2000 rows.
        """
        if not query or not isinstance(query, str) or not query.strip():
            return "Error: SQL query must be a non-empty string."
        normalized_query = query.strip()
        cleaned_query = re.sub(r"^(?:/\*.*?\*/|--[^\r\n]*[\r\n]*)+", "", normalized_query, flags=re.DOTALL).strip()
        first_word = cleaned_query.split()[0].upper() if cleaned_query.split() else ""
        if first_word not in ("SELECT", "WITH", "EXPLAIN", "PRAGMA"):
            return "Error: Only read-only queries (SELECT, WITH ... SELECT, EXPLAIN, PRAGMA) are permitted."
        max_results = max(1, min(int(max_results), 2000))
        try:
            ro_uri = f"file:{self._history.path}?mode=ro"
            connection = sqlite3.connect(ro_uri, uri=True, timeout=30)
            try:
                cursor = connection.cursor()
                cursor.execute(normalized_query)
                if not cursor.description:
                    return "Query executed successfully. 0 rows returned (no columns)."
                columns = [desc[0] for desc in cursor.description]
                fetched_rows = cursor.fetchmany(max_results + 1)
            finally:
                connection.close()
        except sqlite3.Error as error:
            return f"SQLite error: {error}"
        except Exception as error:
            return f"Error executing SQL query: {error}"
        if not fetched_rows:
            return f"Query returned 0 rows. Columns: {', '.join(columns)}"
        rows = fetched_rows[:max_results]
        formatted_rows = []
        formatted_rows.append("| " + " | ".join(columns) + " |")
        formatted_rows.append("| " + " | ".join(["---"] * len(columns)) + " |")
        for row in rows:
            row_cells = []
            for cell in row:
                if cell is None:
                    val = "NULL"
                elif isinstance(cell, bytes):
                    val = f"<blob {len(cell)} bytes>"
                else:
                    val = str(cell).replace("\r\n", " ").replace("\n", " ").replace("\r", " ").replace("|", r"\|")
                row_cells.append(val)
            formatted_rows.append("| " + " | ".join(row_cells) + " |")
        result = "\n".join(formatted_rows)
        if len(fetched_rows) > max_results:
            result += f"\n\n(Showing first {max_results} rows. More results exist; use LIMIT/OFFSET or more specific WHERE clauses to refine.)"
        else:
            result += f"\n\n({len(rows)} row{'s' if len(rows) != 1 else ''} returned)"
        return result

@llm.hookimpl
def register_tools(register):
    history = ChatHistoryTools()
    register(history.search_chat_history, "search_chat_history")
    register(history.get_chat_history, "get_chat_history")
    register(history.query_chat_history_sql, "query_chat_history_sql")
    register(history.get_message_context, "get_message_context")
    register(history.search_with_context, "search_with_context")

__all__ = ["ChatHistoryStore","ChatHistoryTools","ChatMessage","get_chat_history_path","get_chat_history_store","register_tools"]
