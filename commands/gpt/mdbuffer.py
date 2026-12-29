import re
import string
import textwrap
import unicodedata
from enum import Enum, auto


class MarkdownState(Enum):
    PROSE = auto()
    CODE_BLOCK = auto()
    TABLE = auto()
    LIST = auto()


def _get_context_for_line(line: str) -> MarkdownState:
    stripped_line = line.strip()
    if stripped_line.startswith("```"):
        return MarkdownState.CODE_BLOCK
    # Table: require at least 2 pipes and pipe at start/end to avoid
    # misclassifying prose containing | as a table.
    # Also catch separator rows like |---|---|
    if stripped_line.count("|") >= 2 and (
        stripped_line.startswith("|") or stripped_line.endswith("|")
    ):
        return MarkdownState.TABLE
    if re.match(r"^\s*(\d+[\.\)]|[\*\-\+])\s+", line):
        return MarkdownState.LIST
    return MarkdownState.PROSE


def _is_punctuation(ch: str) -> bool:
    if not ch:
        return False
    return ch in string.punctuation or unicodedata.category(ch).startswith("P")


_CODE_SPAN_RE = re.compile(r"`[^`\n]*?`|`[^`\n]*$")


def _wrap_single_line(line: str, width: int) -> str:
    if not line or width <= 0 or len(line) <= width:
        return line
    wrapper = textwrap.TextWrapper(
        width=width,
        break_long_words=True,
        break_on_hyphens=False,
        replace_whitespace=False,
        drop_whitespace=True,
    )
    try:
        return wrapper.fill(line)
    except Exception:
        return textwrap.fill(line, width)


def wrap(s, width):
    lines = s.split("\n")
    if s.endswith("\n") and lines and lines[-1] == "":
        lines.pop()
    out = []
    for line in lines:
        if not line or width <= 0:
            out.append(line)
            continue
        out.append(_wrap_single_line(line, width))
    return "\n".join(out)


def _balance_inline_md_line(
    line,
    in_code=False,
    bold_ast=False,
    italic_ast=False,
    bold_us=False,
    italic_us=False,
):
    if not line:
        return line, in_code, bold_ast, italic_ast, bold_us, italic_us
    prefix_list = []
    if in_code:
        prefix_list.append("`")
    if bold_ast:
        prefix_list.append("**")
    if italic_ast:
        prefix_list.append("*")
    if bold_us:
        prefix_list.append("__")
    if italic_us:
        prefix_list.append("_")
    prefix = "".join(prefix_list)
    i = 0
    L = len(line)
    bullet_match = re.match(r"^\s*(\d+[\.\)]|[\*\-\+])\s+", line)
    bullet_end = bullet_match.end() if bullet_match else 0
    while i < L:
        ch = line[i]
        if ch == "\\" and i + 1 < L:
            i += 2
            continue
        if ch == "`":
            run = 1
            j = i + 1
            while j < L and line[j] == "`":
                run += 1
                j += 1
            if run % 2 == 1:
                in_code = not in_code
            i = j
            continue
        if in_code:
            i += 1
            continue
        if i < bullet_end and bullet_match:
            i += 1
            continue
        if ch in ("*", "_"):
            c = ch
            run = 1
            j = i + 1
            while j < L and line[j] == c:
                run += 1
                j += 1
            prev_char = line[i - 1] if i > 0 else None
            next_char = line[j] if j < L else None
            is_prev_ws = prev_char is None or prev_char.isspace()
            is_next_ws = next_char is None or next_char.isspace()
            is_prev_punct = _is_punctuation(prev_char)
            is_next_punct = _is_punctuation(next_char)
            left_flanking = not is_next_ws and (
                not is_next_punct or (is_prev_ws or is_prev_punct)
            )
            right_flanking = not is_prev_ws and (
                not is_prev_punct or (is_next_ws or is_next_punct)
            )
            if c == "*":
                can_open = left_flanking
                can_close = right_flanking
                if run >= 3:
                    if can_close and (bold_ast or italic_ast):
                        bold_ast = False
                        italic_ast = False
                    elif can_open:
                        bold_ast = True
                        italic_ast = True
                    elif can_close:
                        bold_ast = False
                        italic_ast = False
                elif run == 2:
                    if can_close and bold_ast:
                        bold_ast = False
                    elif can_open and not bold_ast:
                        bold_ast = True
                    elif can_close:
                        bold_ast = False
                    elif can_open:
                        bold_ast = True
                elif run == 1:
                    if can_close and italic_ast:
                        italic_ast = False
                    elif can_open and not italic_ast:
                        italic_ast = True
                    elif can_close:
                        italic_ast = False
                    elif can_open:
                        italic_ast = True
            else:
                can_open = left_flanking and (not right_flanking or is_prev_punct)
                can_close = right_flanking and (not left_flanking or is_next_punct)
                if run >= 2:
                    if can_close and bold_us:
                        bold_us = False
                    elif can_open and not bold_us:
                        bold_us = True
                    elif can_close:
                        bold_us = False
                    elif can_open:
                        bold_us = True
                elif run == 1:
                    if can_close and italic_us:
                        italic_us = False
                    elif can_open and not italic_us:
                        italic_us = True
                    elif can_close:
                        italic_us = False
                    elif can_open:
                        italic_us = True
            i = j
            continue
        i += 1
    closers = []
    if italic_us:
        closers.append("_")
    if bold_us:
        closers.append("__")
    if italic_ast:
        closers.append("*")
    if bold_ast:
        closers.append("**")
    if in_code:
        closers.append("`")
    if closers:
        balanced_line = prefix + line + "".join(closers)
    else:
        balanced_line = prefix + line
    return balanced_line, in_code, bold_ast, italic_ast, bold_us, italic_us


def _balance_inline_md_text(
    text: str, state: MarkdownState, inline_state=None
) -> (str, tuple):
    if (
        state not in (MarkdownState.PROSE, MarkdownState.LIST, MarkdownState.TABLE)
        or not text
    ):
        return text, inline_state
    if inline_state is None:
        inline_state = (False, False, False, False, False)
    parts = text.split("\n")
    balanced_lines = []
    curr = inline_state
    for idx, l in enumerate(parts):
        nl = "\n" if idx < len(parts) - 1 else ""
        if idx == len(parts) - 1 and l == "" and text.endswith("\n"):
            continue
        l_bal, *curr = _balance_inline_md_line(l, *curr)
        balanced_lines.append(l_bal + nl)
    return "".join(balanced_lines), tuple(curr)


class MarkdownOutputBuffer:
    def __init__(self, colour, wrap_width, output_fn):
        self.colour = colour
        self.output_fn = output_fn
        self.wrap_width = wrap_width
        self.current_state = MarkdownState.PROSE
        self.multiline_buffer = ""
        self.sentence_accumulator = ""
        self.inline_state = (False, False, False, False, False)

    def add_chunk(self, chunk: str):
        self.sentence_accumulator += chunk
        while "\n" in self.sentence_accumulator:
            line, self.sentence_accumulator = self.sentence_accumulator.split("\n", 1)
            self._process_line(line)

    def _process_line(self, line: str):
        line_context = _get_context_for_line(line)
        if (
            self.current_state == MarkdownState.LIST
            and line.startswith(("  ", "\t"))
            and line.strip()
        ):
            line_context = MarkdownState.LIST
        # Continuation: blank line ends TABLE/LIST, otherwise indented/pipe lines stay in block
        if line_context == MarkdownState.CODE_BLOCK and line.strip().startswith("```"):
            if self.current_state == MarkdownState.CODE_BLOCK:
                self.multiline_buffer += line + "\n"
                self._flush()
                self.current_state = MarkdownState.PROSE
            else:
                self._flush(force_wrap=True)
                self.current_state = MarkdownState.CODE_BLOCK
                self.multiline_buffer += line + "\n"
            return
        if (
            line_context != self.current_state
            and self.current_state != MarkdownState.CODE_BLOCK
        ):
            is_prose_to_block = self.current_state == MarkdownState.PROSE
            self._flush(force_wrap=is_prose_to_block)
            self.current_state = line_context
        self.multiline_buffer += line + "\n"
        if self.current_state == MarkdownState.PROSE:
            had_trailing_newline = self.multiline_buffer.endswith("\n")
            wrapped_prose = wrap(self.multiline_buffer, max(0, self.wrap_width))
            wrapped_lines = wrapped_prose.split("\n")
            if len(wrapped_lines) > 1:
                last_line = wrapped_lines.pop()
                balanced_parts = []
                for wl in wrapped_lines:
                    wl_bal, *self.inline_state = _balance_inline_md_line(
                        wl, *self.inline_state
                    )
                    balanced_parts.append(wl_bal)
                balanced = "\n".join(balanced_parts) + "\n"
                if balanced:
                    self.output_fn(balanced, colour=self.colour, markdown=True)
                self.multiline_buffer = last_line
                if had_trailing_newline:
                    self.multiline_buffer += "\n"
        elif self.current_state in (MarkdownState.LIST, MarkdownState.TABLE):
            # FIX: buffer whole block, do NOT emit line-by-line.
            # Markdown tables/lists only render when sent as a single block.
            # They are flushed on state change (_flush) or finalize().
            pass

    def _flush(self, force_wrap=False):
        if self.multiline_buffer:
            output = (
                wrap(self.multiline_buffer, max(0, self.wrap_width))
                if (force_wrap and self.current_state == MarkdownState.PROSE)
                else self.multiline_buffer
            )
            output, _ = _balance_inline_md_text(
                output, self.current_state, self.inline_state
            )
            self.output_fn(output, colour=self.colour, markdown=True)
            self.multiline_buffer = ""
        self.inline_state = (False, False, False, False, False)

    def finalize(self):
        if self.sentence_accumulator:
            self.multiline_buffer += self.sentence_accumulator
            self.sentence_accumulator = ""
            # re-evaluate last partial line state if we were in PROSE but it looks like TABLE/LIST
            # (handles streams with no trailing newline)
            if (
                self.current_state == MarkdownState.PROSE
                and self.multiline_buffer.strip()
            ):
                ctx = _get_context_for_line(
                    self.multiline_buffer.strip().split("\n")[-1]
                )
                if ctx in (MarkdownState.TABLE, MarkdownState.LIST):
                    # flush pending prose first, then treat remainder as block
                    self._flush(force_wrap=True)
                    self.current_state = ctx
        if self.current_state == MarkdownState.CODE_BLOCK:
            self.output_fn(self.multiline_buffer, colour=self.colour, markdown=True)
            self.multiline_buffer = ""
        elif self.current_state == MarkdownState.PROSE:
            output = wrap(self.multiline_buffer, max(0, self.wrap_width))
            output, self.inline_state = _balance_inline_md_text(
                output, self.current_state, self.inline_state
            )
            self.output_fn(output, colour=self.colour, markdown=True)
            self.multiline_buffer = ""
        else:
            if self.multiline_buffer:
                output, self.inline_state = _balance_inline_md_text(
                    self.multiline_buffer, self.current_state, self.inline_state
                )
                self.output_fn(output, colour=self.colour, markdown=True)
                self.multiline_buffer = ""
        self.inline_state = (False, False, False, False, False)
