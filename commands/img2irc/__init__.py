import llm
import time
import os
import shlex
import tempfile
import requests
from img2irc import Advanced, defaults


OPTION_ALIASES = {
    # Older callers and stored settings still use these smoothing names.
    'fix': 'smooth',
    'passes': 'smooth_orders',
    'score_fix': 'smooth',
    'score_fix_candidates': 'smooth_candidates',
    'score_fix_orderings': 'smooth_orders',
    'score_fix_geometry_first': 'smooth_shapes',
    'score_fix_neighborhood_guard': 'smooth_neighbors',
}

GLYPH_GROUP_ALIASES = {
    'hb': 'eighth.h',
    'vb': 'eighth.v',
    'p2': 'polygons',
}


def img2irc(source, **options) -> str:
    """Convert an image source to text using the native Python bindings.

    Accept native image sources/options and the existing command's legacy names
    and compound strings. URLs retain the command's download headers.
    """
    renderer = Advanced(include_preview=False)
    for key, value in options.items():
        key = key.removeprefix('--').replace('-', '_')
        renderer.set(OPTION_ALIASES.get(key, key), value)

    # Let the package resolve its aliases first so coercion uses native types.
    native_defaults = defaults()
    for key, value in renderer.options.items():
        default = native_defaults.get(key)
        if key in ('scale', 'crop', 'trim') and isinstance(value, str):
            separator = ':' if key == 'scale' else ','
            number = float if key == 'scale' else int
            value = [number(part.strip() or '0') for part in value.split(separator)]
            if key == 'trim':
                if len(value) == 1:
                    value *= 4
                elif len(value) == 2:
                    value *= 2
                elif len(value) == 3:
                    value.append(value[1])
        elif key == 'glyphs' and isinstance(value, (list, tuple)):
            value = [
                GLYPH_GROUP_ALIASES.get(group, group)
                for groups in value
                for group in groups.replace(',', ' ').split()
            ]
        elif isinstance(default, bool) and isinstance(value, str):
            if value.lower() in ('true', 'false'):
                value = value.lower() == 'true'
        renderer.set(key, value)

    path = source
    temporary_path = None
    if isinstance(source, (str, os.PathLike)):
        original = os.fspath(source)
        path = resolve_path(original)
        if path != original:
            temporary_path = path
    try:
        return renderer.generate(path).content
    finally:
        if temporary_path is not None and os.path.exists(temporary_path):
            os.unlink(temporary_path)


def parse_args(arg_string: str) -> dict:
    tokens = shlex.split(arg_string)
    args = {}
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token.startswith("+"):  # boolean flag
            key = token.lstrip("+")
            args[key] = True
            i += 1
        else:  # key with value
            key = token
            if i + 1 < len(tokens):
                val = tokens[i + 1]
                # try to coerce to int or float if possible
                try:
                    val = int(val)
                except ValueError:
                    try:
                        val = float(val)
                    except ValueError:
                        pass
                args[key] = val
                i += 2
            else:
                # dangling key with no value
                args[key] = None
                i += 1
    return args

def resolve_path(source: str) -> str:
    """If source is a URL, download it to a temp file and return the local path."""
    if source.startswith(('http://', 'https://')):
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36'
        }
        with requests.get(source, headers=headers, stream=True, timeout=30) as resp:
            resp.raise_for_status()
            ct = resp.headers.get('content-type', '')
            if 'png' in ct:
                ext = '.png'
            elif 'jpeg' in ct or 'jpg' in ct:
                ext = '.jpg'
            elif 'gif' in ct:
                ext = '.gif'
            elif 'webp' in ct:
                ext = '.webp'
            elif 'bmp' in ct:
                ext = '.bmp'
            else:
                ext = '.img'
            fd, tmp_path = tempfile.mkstemp(suffix=ext)
            try:
                with os.fdopen(fd, 'wb') as f:
                    for chunk in resp.iter_content(chunk_size=8192):
                        f.write(chunk)
            except BaseException:
                os.unlink(tmp_path)
                raise
        return tmp_path
    return source

class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'^(\?)?!img2irc\s+(\S+)(?:\s+(.+))?$'
    trigger_on = ['pubmsg', 'privmsg']
    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        args = self.args

        # Check if invoked with ?! (args[0] captures the "?" group)
        show_timing = bool(args[0])  # True if "?" was present

        default = {'render': 'irc', 'font_size': 14}
        options = parse_args(args[2]) if len(args) > 2 and args[2] else {}
        final = default | options

        start = time.perf_counter() if show_timing else None
        output = img2irc(args[1], **final)
        if show_timing:
            elapsed = time.perf_counter() - start
            print(f"[completed in {elapsed:.2f}s]")

        for line in output.splitlines():
            print(line)
