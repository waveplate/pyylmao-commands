"""Inspect and edit command packages through the GPT tool registry."""

import logging
from subprocess import CalledProcessError
from threading import Lock

import llm
from pyylmao.acl import acl_manager
from pyylmao.llm_usage import current_scope
from pyylmao.utils import (
    ensure_packages,
    git_commit_command,
    git_init_if_needed,
    has_valid_entrypoint,
    toggle_command,
)

from .editing import (
    READ_LINES,
    TextEdit,
    apply_edits,
    command_file,
    default_pattern,
    preview_diff,
    replace_source,
    revision,
    source_view,
    trigger_edit,
    trigger_pattern,
    validate_source,
)

logger = logging.getLogger(__name__)
_write_lock = Lock()


def _save(name, path, original, updated, commit_message, *, enable=False):
    if not commit_message.strip():
        raise ValueError("Supply a commit message.")
    if not (path.parent / ".git").exists():
        try:
            git_init_if_needed(name)
        except CalledProcessError as exc:
            raise ValueError("Could not initialize command Git history.") from exc
    replace_source(path, original, updated)

    warnings = []
    try:
        git_commit_command(name, commit_message, filename=path.name)
    except Exception:
        logger.exception("Failed to commit %s/%s", name, path.name)
        warnings.append("File saved. Git commit failed.")
    if enable:
        try:
            toggle_command(name, True, exception_if_missing=False)
        except Exception:
            logger.exception("Failed to enable %s", name)
            warnings.append("File saved. Enabling the command failed.")
    return "\n" + "\n".join(warnings) if warnings else ""


class CmdTools(llm.Toolbox):
    name = "Command Tool"
    regexes = [r"modify", r"command", r"fix", r"proc"]

    def get_command_info(self, name: str) -> str:
        """List a command's files with line counts and byte sizes, plus its IRC pattern."""
        try:
            entrypoint = command_file(name, "__init__.py")
            if not entrypoint.parent.is_dir():
                return f"Command '{name}' does not exist."
            lines = [name]
            entrypoint_source = None
            if entrypoint.is_file():
                try:
                    entrypoint_source = entrypoint.read_text(encoding="utf-8")
                    pattern = trigger_pattern(entrypoint_source)
                    if pattern:
                        lines.append(f"IRC pattern: {pattern[:300]}")
                except ValueError as exc:
                    lines.append(f"Could not read IRC pattern: {exc}")
            files = [
                path for path in sorted(entrypoint.parent.iterdir())
                if not path.is_symlink() and path.is_file()
                and (path.suffix == ".py" or path.name in ("requirements.txt", "_kv_initial.json"))
            ]
            for path in files[:READ_LINES]:
                if path == entrypoint and entrypoint_source is not None:
                    line_count = entrypoint_source.count("\n")
                    if entrypoint_source and not entrypoint_source.endswith("\n"):
                        line_count += 1
                else:
                    with path.open(encoding="utf-8", errors="replace") as source:
                        line_count = sum(1 for _ in source)
                unit = "line" if line_count == 1 else "lines"
                lines.append(f"- {path.name} ({line_count} {unit}, {path.stat().st_size} bytes)")
            if len(files) > READ_LINES:
                lines.append(f"... {len(files) - READ_LINES} more files")
            return "\n".join(lines)
        except (OSError, ValueError) as exc:
            return f"Error inspecting {name}: {exc}"

    def read_command_file(
        self, name: str, filename: str = "__init__.py", start_line: int = 1,
        end_line: int | None = None, query: str = "", symbol: str = "",
    ) -> str:
        """Read a bounded source excerpt and its revision before editing.

        Use 1-based inclusive line ranges, query for literal matches with line
        numbers, or symbol for a Python definition like Command._onload. Copy
        source text as shown. Continue at the next line if output is capped.
        """
        try:
            path = command_file(name, filename)
            source = path.read_bytes().decode("utf-8")
            return source_view(name, path, source, start_line, end_line, query, symbol)
        except (OSError, ValueError) as exc:
            return f"Error reading {name}/{filename}: {exc}"

    def edit_command_file(
        self, name: str, edits: list[TextEdit], commit_message: str,
        filename: str = "__init__.py", dry_run: bool = False, expected_revision: str = "",
    ) -> str:
        """Change an existing command file using exact old and new text.

        Match each old string exactly once, in order. Use an empty new string
        to delete. The batch passes static validation before commit. dry_run
        previews the diff. Pass the read revision as expected_revision to
        reject stale edits. Requires access to both command read and write tools.
        """
        scope = current_scope()
        if scope and scope.user is not None and not all(
            acl_manager.is_allowed(scope.user, tool) for tool in ("read_command_file", "write_command_file")
        ):
            return "Error: Editing requires access to read_command_file and write_command_file."

        try:
            with _write_lock:
                path = command_file(name, filename)
                original = path.read_bytes()
                source = original.decode("utf-8")
                base_revision = revision(source)
                if expected_revision and expected_revision != base_revision:
                    raise ValueError(f"Revision changed to {base_revision}. Re-read the target before retrying.")
                updated = apply_edits(source, edits)
                if source == updated:
                    return f"No changes to {name}/{filename}."
                checked = validate_source(
                    path, updated,
                    require_entrypoint=filename == "__init__.py" and has_valid_entrypoint(source),
                )
                if dry_run:
                    diff = preview_diff(filename, source, updated)
                    return f"Preview for {name}/{filename} at {base_revision} ({checked}).\n{diff}"
                warnings = _save(name, path, original, updated, commit_message)
                return f"Updated {name}/{filename} ({checked}, revision {revision(updated)}).{warnings}"
        except (OSError, ValueError) as exc:
            return f"Error editing {name}/{filename}: {exc}"

    def write_command_file(
        self, name: str, pattern: str, code: str, commit_message: str, filename: str = "__init__.py",
    ) -> str:
        """Create or replace a command file. Use edit_command_file for small changes.

        Use llm.Toolbox with optional constructor arguments for tool registration.
        Chat commands set a class pattern and print from _onload. The default
        trigger matches pubmsg text. In register_tools(register), expose typed
        functions that return readable strings. Tool-only modules omit _onload
        and use an empty pattern. Writes commit the target file. Writing
        __init__.py also enables the command.

        Use relative imports between command packages under pyylmao.commands.
        Record dependencies in requirements.txt. Use pyylmao.kv.KvContext with
        a commands.<name> prefix, list paths for literal keys, and .expect(type)
        after get for typed values. _kv_initial.json seeds missing values.
        For multiline sends use pyylmao.routing.send_message. For IRC formatting
        use pyylmao.helpers.md2irc(..., output_fn=print) or Console(irc=True).render_irc.
        For image art import img2irc from ..img2irc and pass render="irc".
        Use pyylmao.chat_history for the chat archive.
        """
        try:
            with _write_lock:
                path = command_file(name, filename)
                original = path.read_bytes() if path.exists() else None
                if filename == "__init__.py":
                    code = default_pattern(code, pattern)
                checked = validate_source(path, code, require_entrypoint=filename == "__init__.py")
                if path.suffix == ".py":
                    try:
                        ensure_packages(code=code)
                    except Exception:
                        logger.exception("Failed to check dependencies for %s/%s", name, filename)
                warnings = _save(name, path, original, code, commit_message, enable=filename == "__init__.py")
                return f"Wrote {name}/{filename} ({checked}, revision {revision(code)}).{warnings}"
        except (OSError, ValueError) as exc:
            return f"Error writing {name}/{filename}: {exc}"

    def revise_pattern(self, name: str, pattern: str) -> str:
        """Replace the existing IRC trigger regex and commit the entrypoint."""
        try:
            with _write_lock:
                path = command_file(name, "__init__.py")
                original = path.read_bytes()
                source = original.decode("utf-8")
                updated = trigger_edit(source, pattern)
                if source == updated:
                    return f"No changes to the {name} trigger."
                validate_source(path, updated)
                warnings = _save(name, path, original, updated, f"Revise {name} trigger pattern")
                return f"Updated IRC trigger for {name}.{warnings}"
        except (OSError, ValueError) as exc:
            return f"Error revising {name} trigger: {exc}"

    def install_packages(self, packages: list[str]) -> str:
        """Install Python packages via uv when a command needs new dependencies."""
        try:
            results = ensure_packages(packages=packages)
        except Exception as exc:
            logger.exception("Error installing packages")
            return f"Error installing packages: {exc}"
        lines = []
        for package, info in results.items():
            status = info.get("status", "unknown")
            detail = info.get("exception")
            lines.append(f"{package}: {status}" + (f" ({detail})" if detail else ""))
        return "\n".join(lines) or "No packages to install."


@llm.hookimpl
def register_tools(register):
    tools = CmdTools()
    register(tools.get_command_info, "get_command_info")
    register(tools.read_command_file, "read_command_file")
    register(tools.edit_command_file, "edit_command_file")
    register(tools.write_command_file, "write_command_file")
    register(tools.revise_pattern, "revise_pattern")
    register(tools.install_packages, "install_packages")
