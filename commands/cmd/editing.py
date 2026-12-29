"""Bounded source views and validated text edits for command files."""

import ast
import difflib
import hashlib
import importlib.util
import json
import os
import re
import stat
from io import StringIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing_extensions import TypedDict

from pyylmao.utils import cmd_entrypoint_path, has_valid_entrypoint


READ_LINES = 120
READ_BYTES = 8000
SEARCH_MATCHES = 20
DIFF_BYTES = 5000


class TextEdit(TypedDict):
    old: str
    new: str


def command_file(name: str, filename: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ValueError("Use a command name with letters, digits, underscores, or hyphens.")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", filename) or ".." in filename or filename in (".", ".git"):
        raise ValueError("Use a filename in the command directory, such as __init__.py.")
    path = Path(cmd_entrypoint_path(name)).parent / filename
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError(f"{name}/{filename} is a symbolic link.")
    return path


def revision(source: str) -> str:
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:12]


def _python_tree(source: str) -> ast.Module:
    try:
        return ast.parse(source)
    except SyntaxError as exc:
        raise ValueError(f"Python line {exc.lineno}: {exc.msg}") from exc


def _symbol_lines(source: str, symbol: str) -> tuple[int, int]:
    body = _python_tree(source).body
    for name in symbol.split("."):
        definitions = [
            item for item in body
            if isinstance(item, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == name
        ]
        if len(definitions) != 1:
            raise ValueError(f"Cannot resolve {symbol} uniquely. Use query or a line range.")
        node = definitions[0]
        body = node.body
    first = min([node.lineno, *(item.lineno for item in node.decorator_list)])
    return first, node.end_lineno


def source_view(
    name: str, path: Path, source: str, start_line: int, end_line: int | None, query: str, symbol: str,
) -> str:
    if symbol:
        if path.suffix != ".py" or query or start_line != 1 or end_line is not None:
            raise ValueError("Use symbol by itself on a Python file.")
        start_line, end_line = _symbol_lines(source, symbol)
    lines = StringIO(source, newline="").readlines()
    if start_line < 1 or (end_line is not None and end_line < start_line):
        raise ValueError("Use a 1-based start_line and an end_line at or after it.")
    header = f"{name}/{path.name} | {len(lines)} lines | revision {revision(source)}"
    if not lines:
        return f"{header}\nEmpty file."
    if start_line > len(lines):
        raise ValueError(f"Start line {start_line} is past the end of the file ({len(lines)} lines).")
    stop = len(lines) if end_line is None else min(len(lines), end_line)
    if query:
        matches = []
        for number in range(start_line, stop + 1):
            line = lines[number - 1].rstrip("\r\n")
            index = line.find(query)
            if index < 0:
                continue
            if len(matches) == SEARCH_MATCHES:
                matches.append(f"More matches. Continue with start_line={number}.")
                break
            left = max(0, index - 80)
            right = min(len(line), left + 220)
            excerpt = ("…" if left else "") + line[left:right] + ("…" if right < len(line) else "")
            matches.append(f"{number}: {excerpt}")
        return header + "\n" + "\n".join(matches or ["No literal matches in the requested lines."])

    selected = []
    byte_count = 0
    for line in lines[start_line - 1:min(stop, start_line + READ_LINES - 1)]:
        size = len(line.encode("utf-8"))
        if byte_count + size > READ_BYTES:
            break
        selected.append(line)
        byte_count += size
    if not selected:
        return (
            f"{header}\nLine {start_line} exceeds the read limit. "
            f"Search with query, or continue at line {start_line + 1}."
        )
    last = start_line + len(selected) - 1
    content = "".join(selected)
    fence = "`" * max(3, 1 + max((len(run) for run in re.findall(r"`+", content)), default=0))
    language = "python" if path.suffix == ".py" else ""
    separator = "" if content.endswith("\n") else "\n"
    output = f"{header}\nLines {start_line}-{last}\n{fence}{language}\n{content}{separator}{fence}"
    if last < stop:
        output += f"\nContinue with start_line={last + 1} and end_line={stop}."
    return output


def apply_edits(source: str, edits: list[TextEdit]) -> str:
    if not isinstance(edits, list) or not edits:
        raise ValueError("Supply at least one edit with old and new text.")
    crlf = "\r\n" in source and "\n" not in source.replace("\r\n", "")
    for index, edit in enumerate(edits, 1):
        if not isinstance(edit, dict) or not all(isinstance(edit.get(key), str) for key in ("old", "new")):
            raise ValueError(f"Edit {index} needs old and new strings.")
        old, new = edit["old"], edit["new"]
        if not old:
            raise ValueError(f"Edit {index} needs non-empty old text. Include an unchanged line to anchor an insertion.")
        if crlf:
            old = old.replace("\r\n", "\n").replace("\n", "\r\n")
            new = new.replace("\r\n", "\n").replace("\n", "\r\n")
        start = source.find(old)
        if start < 0:
            raise ValueError(f"Edit {index} did not match. Re-read the target lines and copy their exact text.")
        if source.find(old, start + 1) >= 0:
            raise ValueError(f"Edit {index} matched more than once. Include surrounding text to make it unique.")
        source = source[:start] + new + source[start + len(old):]
    return source


def _trigger_target(tree: ast.Module) -> str:
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "entrypoint":
            return "pattern"
    toolboxes = [
        node.name for node in tree.body if isinstance(node, ast.ClassDef)
        and any(ast.unparse(base) in ("llm.Toolbox", "Toolbox") for base in node.bases)
    ]
    return f"{min(toolboxes)}.pattern" if toolboxes else "pattern"


def _pattern_value(tree: ast.Module, target: str) -> ast.expr | None:
    owner, _, attr = target.rpartition(".")
    scopes = [(target, tree.body)]
    if owner:
        scopes.extend((attr, node.body) for node in tree.body if isinstance(node, ast.ClassDef) and node.name == owner)
    for name, body in scopes:
        for node in reversed(body):
            if isinstance(node, ast.Assign) and any(ast.unparse(item) == name for item in node.targets):
                return node.value
            if isinstance(node, ast.AnnAssign) and ast.unparse(node.target) == name and node.value is not None:
                return node.value
    return None


def _check_pattern(pattern: str) -> None:
    try:
        re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"Invalid IRC trigger pattern: {exc}") from exc


def trigger_pattern(source: str) -> str:
    tree = _python_tree(source)
    value = _pattern_value(tree, _trigger_target(tree))
    return value.value if isinstance(value, ast.Constant) and isinstance(value.value, str) else ""


def default_pattern(source: str, pattern: str) -> str:
    if not pattern:
        return source
    tree = _python_tree(source)
    target = _trigger_target(tree)
    if _pattern_value(tree, target) is not None:
        return source
    _check_pattern(pattern)
    return source + f"\n\n{target} = {pattern!r}\n"


def trigger_edit(source: str, pattern: str) -> str:
    if not pattern:
        raise ValueError("Supply an IRC trigger pattern.")
    _check_pattern(pattern)
    tree = _python_tree(source)
    value = _pattern_value(tree, _trigger_target(tree))
    if value is None:
        raise ValueError("No trigger assignment found. Use edit_command_file to add one.")
    if isinstance(value, ast.Constant) and value.value == pattern:
        return source
    encoded = source.encode("utf-8")
    lines = encoded.splitlines(keepends=True)
    start = sum(len(line) for line in lines[:value.lineno - 1]) + value.col_offset
    end = sum(len(line) for line in lines[:value.end_lineno - 1]) + value.end_col_offset
    return (encoded[:start] + repr(pattern).encode("utf-8") + encoded[end:]).decode("utf-8")


def validate_source(path: Path, source: str, *, require_entrypoint: bool = False) -> str:
    if path.suffix == ".py":
        try:
            compile(source, path.name, "exec")
        except SyntaxError as exc:
            raise ValueError(f"{path.name}:{exc.lineno}: {exc.msg}") from exc
        if require_entrypoint and not has_valid_entrypoint(source):
            raise ValueError("The entrypoint must define an llm.Toolbox or a legacy entrypoint function.")
        if path.name == "__init__.py":
            _check_pattern(trigger_pattern(source))
        return "Python syntax checked"
    if path.suffix == ".json":
        value = json.loads(source)
        if path.name == "_kv_initial.json" and not isinstance(value, dict):
            raise ValueError("_kv_initial.json must contain a JSON object.")
        return "JSON checked"
    return "text change checked"


def preview_diff(filename: str, original: str, updated: str) -> str:
    changes = difflib.unified_diff(
        StringIO(original, newline="").readlines(), StringIO(updated, newline="").readlines(),
        fromfile=f"a/{filename}", tofile=f"b/{filename}", n=2,
    )
    lines = []
    size = 0
    for line in changes:
        text = line.rstrip("\r\n")
        if not line.endswith(("\r", "\n")):
            text += "\n\\ No newline at end of file"
        size += len(text.encode("utf-8")) + 1
        if size > DIFF_BYTES:
            lines.append("[Diff truncated]")
            break
        lines.append(text)
    return "\n".join(lines)


def replace_source(path: Path, original: bytes | None, updated: str) -> None:
    with NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temp = Path(output.name)
        try:
            output.write(updated.encode("utf-8"))
            output.close()
            if (path.read_bytes() if path.exists() else None) != original:
                raise ValueError("File changed during the edit. Re-read it before retrying.")
            if original is not None:
                temp.chmod(stat.S_IMODE(path.stat().st_mode))
            os.replace(temp, path)
            if path.suffix == ".py":
                Path(importlib.util.cache_from_source(str(path))).unlink(missing_ok=True)
        finally:
            temp.unlink(missing_ok=True)
