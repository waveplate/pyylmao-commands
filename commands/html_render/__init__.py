"""Print HTML layouts to the channel through the bot's existing stdout relay."""

import os
import re
import shlex
from typing import Optional
from urllib.parse import urlsplit

import llm


class HTMLTools(llm.Toolbox):
    name = "HTML rendering"
    pattern = r"^!html(?:\s+(.*))?$"
    trigger_on = "pubmsg"
    match_field = "text"
    regexes = [r'html', r'newspaper', r'infographic', r'display']

    def __init__(self, event=None, args=None):
        super().__init__()
        self.event = event
        self.args = args

    def _image_options(self, overrides):
        """Merge defaults + kvstore settings + per-call overrides.

        Used by both the !html command path and the render_html tool path
        so tool calls still overlay stored img2irc settings instead of
        bypassing them.
        """
        from pyylmao.kv.backends.sqlite import KvContext

        def _load(namespace):
            try:
                value = (
                    KvContext(namespace)
                    .get("img2irc", default={})
                    .expect(dict)
                )
            except Exception:
                return {}
            return value if isinstance(value, dict) else {}

        # Actual command namespace takes precedence, legacy render_html
        # namespace kept as fallback for backwards compat.
        configured_old = _load("commands.render_html")
        configured = _load("commands.html_render")
        overrides = overrides or {}
        image_options = {"blocks": "all", **configured_old, **configured, **overrides}
        # Normalize string bools that can come from kvstore / CLI: "true"/"false"
        for key, value in list(image_options.items()):
            if isinstance(value, str) and value.lower() in {"true", "false"}:
                image_options[key] = value.lower() == "true"
        if image_options.get("braille") is True and "blocks" not in overrides:
            image_options.pop("blocks", None)
        return image_options

    def _onload(self):
        raw = (self.args[0] if self.args else "") or ""
        try:
            tokens = shlex.split(raw)
        except ValueError as error:
            print(f"Error: invalid !html arguments: {error}")
            return

        url_index = next(
            (
                i
                for i, token in enumerate(tokens)
                if urlsplit(token).scheme in {"http", "https"}
            ),
            None,
        )
        if url_index is None:
            print("Usage: !html [width=120] [save=note.txt] [img2irc-option=value ...] <https-url>")
            return
        url = tokens[url_index]
        overrides = {}
        width = 120
        save_filename = None
        # Options before URL (existing behaviour) plus save= also accepted after URL.
        option_tokens = tokens[:url_index] + tokens[url_index + 1:]
        for token in option_tokens:
            if "=" not in token:
                # Keep strict validation for pre-URL args, ignore stray post-URL args.
                if token in tokens[:url_index]:
                    print(f"Error: expected key=value before URL, got {token!r}")
                    return
                continue
            key, value = token.split("=", 1)
            key = key.replace("-", "_")
            if key == "save":
                save_filename = value.strip()
                # Must be alphanumeric basename ending in .txt, no paths.
                if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*\.txt", save_filename):
                    print("Error: save filename must be alphanumeric and end in .txt")
                    return
                continue
            if key == "scale":
                try:
                    value = tuple(float(part) for part in value.split(":"))
                except ValueError:
                    print("Error: scale must use the form x:y, such as scale=1:1")
                    return
            elif key in {"crop", "trim"}:
                try:
                    value = tuple(int(part) for part in value.split(","))
                except ValueError:
                    print(f"Error: {key} must be comma-separated integers")
                    return
            elif isinstance(value, str) and value.lower() in {"true", "false"}:
                value = value.lower() == "true"
            elif isinstance(value, str) and value.lower() in {"none", "null"}:
                value = None
            else:
                try:
                    value = int(value)
                except ValueError:
                    try:
                        value = float(value)
                    except ValueError:
                        pass
            if key == "width":
                if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                    print("Error: width must be a positive number of character columns")
                    return
                width = value
            else:
                overrides[key] = value

        try:
            import requests
            from html2irc import html_to_irc

            response = requests.get(
                url, timeout=20, headers={"User-Agent": "pyylmao-bot !html"}
            )
            response.raise_for_status()
            html_content = response.content.decode("utf-8")
            image_options = self._image_options(overrides)
            output = html_to_irc(
                html_content,
                width=width,
                base_url=response.url,
                image_options=image_options,
            )
        except Exception as exc:
            print(f"Error: !html failed: {exc}")
            return
        if save_filename:
            try:
                base_dir = "/usr/src/app/www"
                os.makedirs(base_dir, exist_ok=True)
                target = os.path.join(base_dir, save_filename)
                # Contain within base_dir (defence in depth; regex already blocks traversal).
                if os.path.abspath(target) != os.path.join(os.path.abspath(base_dir), save_filename):
                    print("Error: save filename must be alphanumeric and end in .txt")
                    return
                with open(target, "w", encoding="utf-8") as handle:
                    handle.write(output)
            except Exception as exc:
                print(f"Error: !html save failed: {exc}")
                return
        print(output, end="")

    def render_html(
        self,
        html: str,
        width: int = 120,
        css: str = "",
        base_url: Optional[str] = None,
        img2irc: Optional[dict] = None,
    ) -> None:
        """Display an HTML fragment or page directly in IRC. The tool prints it, so skip echoing it afterward.

        Layout uses character cells. Prefer tables, simple flex/grid, or
        column-count. Use ch for cells and percentages for relative widths.
        Multibyte glyphs and color codes also count toward the IRC byte limit.
        Headings fit Figlet fonts automatically. Use figlet-size: 0 for plain
        text or figlet-overflow: wrap for longer titles.

        Images render as art on their own lines. Give them alt text and let
        height follow aspect ratio. For inline SVG use viewBox, CSS width, an
        opaque background, and thick strokes. base_url resolves relative assets.
        img2irc overrides stored commands.html_render.img2irc options for this call.
        """
        from html2irc import html_to_irc

        image_options = self._image_options(img2irc)
        output = html_to_irc(
            html,
            width=width,
            css=css,
            base_url=base_url,
            image_options=image_options,
        )
        print(output, end="")


@llm.hookimpl
def register_tools(register):
    register(HTMLTools().render_html, "render_html")
