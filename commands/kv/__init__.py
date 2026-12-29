"""Query and manipulate the key-value store from IRC."""

import json
import logging
import re
import time

from pyylmao.kv.backends.sqlite import KvContext, KvFlag, _db_path, kv_backend_info

pattern = r'^!kv ([a-z0-9]+)(?: ([^ ]+))?(?: (.*))?$'
description = "Query and manipulate the key-value store"
usage = "!kv <get|raw|set|append|del|query|merge|info|keys> [path] [value] [+flags]"

logger = logging.getLogger(__name__)


def mask_kv_value(path_or_query, val):
    tokens = re.split(r'[^a-zA-Z0-9_]', str(path_or_query))
    if any(t.startswith('__') for t in tokens):
        if isinstance(val, dict):
            count, suffix = len(val), "keys"
        elif isinstance(val, list):
            count, suffix = len(val), "items"
        elif isinstance(val, str):
            count, suffix = len(val), "chars"
        else:
            count, suffix = 1, "entry"
        return f"[hidden, {count} {suffix} omitted]"

    def recurse(v):
        if isinstance(v, dict):
            new_v = {}
            for k, member in v.items():
                if isinstance(k, str) and k.startswith("__"):
                    if isinstance(member, dict):
                        count, suffix = len(member), "keys"
                    elif isinstance(member, list):
                        count, suffix = len(member), "items"
                    elif isinstance(member, str):
                        count, suffix = len(member), "chars"
                    else:
                        count, suffix = 1, "entry"
                    new_v[k] = f"[hidden, {count} {suffix} omitted]"
                else:
                    new_v[k] = recurse(member)
            return new_v
        if isinstance(v, list):
            return [recurse(item) for item in v]
        return v

    return recurse(val)


def _coerce_value(val):
    s = str(val).strip()
    if not s:
        return s
    lower = s.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    if lower == "null":
        return None
    if (s.startswith('{') and s.endswith('}')) or (s.startswith('[') and s.endswith(']')):
        try:
            return json.loads(s)
        except Exception:
            pass
    try:
        return float(s) if '.' in s else int(s)
    except ValueError:
        return s


def _parse_flags(text):
    flags = set()
    tokens = []
    for part in text.split():
        if part.startswith('+'):
            flags.add(part[1:].lower())
        else:
            tokens.append(part)
    return flags, " ".join(tokens)


def entrypoint(args, channel, nickname, username, hostname):
    op = args[0].lower()
    all_args_text = " ".join(filter(None, [args[1], args[2]]))
    flags, remaining_text = _parse_flags(all_args_text)

    parts = remaining_text.split(None, 1)
    path = parts[0] if parts else "."
    value_str = parts[1] if len(parts) > 1 else ""
    value = _coerce_value(value_str)

    store = KvContext()
    if "stats" in flags:
        store.flags(KvFlag.STATS)
    if "update" in flags:
        store.flags(KvFlag.UPDATE)

    query_path = path
    try:
        t0 = time.perf_counter()
        result = None

        if op == "info":
            info = kv_backend_info()
            print(f"Backend: {info['name']} v{info['version']}")
            print(f"Database: {_db_path()}")
            return

        if op == "keys":
            result = store.keys(path)
        elif op in ("get", "raw"):
            result = store.get(path)
        elif op == "set":
            override = "override" in flags or "force" in flags
            result = store.set(path, value, allow_type_override=override)
            if result.success:
                print(f"\x0303Set\x03 \x02{path}\x02 to:")
                result = store.get(path)
        elif op == "append":
            result = store.append(path, value)
            if result.success:
                print(f"\x0303Appended\x03 to \x02{path}\x02. New value:")
                result = store.get(path)
        elif op in ("del", "rm"):
            result = store.delete(path)
            if result.success:
                print(f"\x0302Deleted\x03 \x02{path}\x02")
        elif op == "query":
            full_query = f"{path} {value_str}".strip() if value_str else path
            query_path = full_query
            result = store.query(full_query)
        elif op == "merge":
            if not isinstance(value, dict):
                print("\x0304Error:\x03 merge requires a JSON object")
                return
            result = store.merge(value, overwrite="override" in flags)
            if result.success:
                print("\x0303Merged\x03 data into store")
        else:
            print(f"Unknown operation: {op}")
            return

        if result:
            if result.success:
                if op not in ("del", "merge"):
                    result._value = mask_kv_value(query_path, result._value)
                if op == "raw":
                    print(json.dumps(result.expect()))
                elif op not in ("del", "merge"):
                    print(str(result))
                if "stats" in flags:
                    stats = result.stats()
                    if stats and str(stats).strip():
                        print("\x02Stats:\x02")
                        print(str(stats))
            else:
                if result.errors:
                    for err in result.errors:
                        print(f"\x0304Error:\x03 {err} - {err.message}")
                else:
                    print("\x0304Operation failed\x03")

        if "time" in flags:
            dt = (time.perf_counter() - t0) * 1000
            print(f"(took {dt:.1f}ms)")
    except Exception as e:
        logger.error(f"KV Error: {e}", exc_info=True)
        print(f"\x0304Error:\x03 {str(e)}")
