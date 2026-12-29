import llm

class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'^!fortune ?(.*)$'

    def __init__(self, event, args, path=None):
        self.event = event
        self.args = args
        if path is not None:
            self.path = path

    def _onload(self):
        args = self.args
        channel = self.event.channel if self.event else ''
        nickname = self.event.nickname if self.event else ''
        username = self.event.username if self.event else ''
        hostname = self.event.hostname if self.event else ''

        import re
        import requests
        import textwrap
        import string
        import json
        import time
        import os
        import random
        from pathlib import Path
        from pyylmao.kv.backends.sqlite import KvContext
        from art import text2art

        kv = KvContext('commands.iching')

        # base path for data.json (self.path / 'data.json')
        _base = getattr(self, 'path', None)
        if _base is None:
            _base = Path(__file__).parent
        else:
            _base = Path(_base)

        def load_hex_data():
            try:
                p = _base / 'data.json'
                with p.open('r', encoding='utf-8') as f:
                    raw = json.load(f)
                d = {}
                for entry in raw:
                    try:
                        n = int(entry.get('number'))
                        d[n] = (entry.get('name', ''), entry.get('description', ''))
                    except Exception:
                        continue
                return d
            except Exception as e:
                print(f"warning: could not load data.json: {e}")
                return {}

        HEX_DATA = load_hex_data()

        QRNG_OUTSHIFT_URL = "https://api.qrng.outshift.com/api/v1/random_numbers"
        QRNG_ANU_URL = "http://qrng.anu.edu.au/wp-content/plugins/colours-plugin/get_one_hex.php"
        HEXAGRAM_BASE = 0x4DBF
        HEXAGRAM_LIST = [63, 0, 34, 17, 58, 23, 16, 2, 59, 55, 56, 7, 47, 61, 8, 4, 38, 25, 48, 3, 37, 41, 1, 32, 39, 57, 33, 30, 18, 45, 14, 28, 15, 60, 5, 40, 43, 53, 10, 20, 49, 35, 62, 31, 6, 24, 22, 26, 46, 29, 36, 9, 11, 52, 44, 13, 27, 54, 19, 50, 51, 12, 42, 21]

        LINE_MAPPING = {
            6: 'old_yin',
            7: 'young_yang',
            8: 'young_yin',
            9: 'old_yang'
        }

        # octant glyphs: FULL=2 lines, TOP=top line, BOTTOM=bottom line, space=0 lines
        # FULL is U+1CD2A, TOP is U+1FB82, BOTTOM is U+1CD27
        OCT_FULL = chr(0x1CD2A)
        OCT_TOP = chr(0x1FB82)
        OCT_BOTTOM = chr(0x1CD27)
        OCT_EMPTY = " "

        def _heads_to_line(heads):
            return {0: 6, 1: 8, 2: 7, 3: 9}[heads]

        def _get_lines_outshift():
            key = llm.get_key('outshift')
            headers = {
                "Content-Type": "application/json",
                "x-id-api-key": key
            }
            data = {
                "encoding": "raw",
                "format": "all",
                "bits_per_block": 3,
                "number_of_blocks": 6
            }
            response = requests.post(QRNG_OUTSHIFT_URL, headers=headers, json=data, timeout=10)
            if response.status_code != 200:
                raise Exception(f"outshift qrng error: {response.status_code} {response.text[:200]}")
            result = response.json()
            nums = result.get("random_numbers", [])
            if len(nums) < 6:
                raise Exception(f"outshift qrng short result: {len(nums)}")
            random_lines = []
            for entry in nums[:6]:
                binary = entry.get("binary", "")
                if binary and len(binary) >= 3:
                    heads = binary.count("1")
                    # if api returns more bits than requested, use popcount of all bits mod? just count capped 0-3
                    # for 3-bit blocks heads is already 0-3
                    if heads > 3:
                        # fallback: use low 3 bits popcount via decimal
                        dec = int(entry.get("decimal", 0))
                        heads = ((dec >> 0) & 1) + ((dec >> 1) & 1) + ((dec >> 2) & 1)
                else:
                    dec = int(entry.get("decimal", 0))
                    heads = ((dec >> 0) & 1) + ((dec >> 1) & 1) + ((dec >> 2) & 1)
                random_lines.insert(0, _heads_to_line(heads))
            return random_lines

        def get_single_random_integer_anu():
            response = requests.get(QRNG_ANU_URL, timeout=10)
            if response.status_code != 200:
                raise Exception(f"Error fetching random byte: {response.status_code}")
            hex_str = response.text.strip()
            if len(hex_str) != 2:
                raise Exception(f"Unexpected hex byte length: {hex_str}")
            byte_value = int(hex_str, 16)
            heads = ((byte_value >> 0) & 1) + ((byte_value >> 1) & 1) + ((byte_value >> 2) & 1)
            return _heads_to_line(heads)

        def get_random_integers():
            # primary: new outshift qrng api (batch, 1 call for 6 lines)
            try:
                return _get_lines_outshift()
            except Exception as e:
                print(f"warning: outshift qrng failed ({e}), falling back to ANU")
            # fallback 1: old ANU per-byte api
            try:
                random_lines = []
                for _ in range(6):
                    n = get_single_random_integer_anu()
                    random_lines.insert(0, n)
                return random_lines
            except Exception as e2:
                print(f"warning: ANU qrng failed ({e2}), falling back to system random")
            # fallback 2: local secure random (3 coin flips per line)
            sr = random.SystemRandom()
            random_lines = []
            for _ in range(6):
                heads = sr.randint(0, 1) + sr.randint(0, 1) + sr.randint(0, 1)
                random_lines.insert(0, _heads_to_line(heads))
            return random_lines

        def build_hexagram(lines):
            hexagram = []
            for line in lines:
                if line in (6, 8):
                    hexagram.append(0)
                elif line in (7, 9):
                    hexagram.append(1)
                else:
                    raise ValueError(f"Invalid line value: {line}. Must be 6, 7, 8, or 9.")
            return hexagram

        def hexagram_to_decimal(hexagram):
            return int(''.join(map(str, hexagram)), 2)

        def transform_lines(lines):
            transformed = []
            for line in lines:
                if line == 6:
                    transformed.append(1)
                elif line == 9:
                    transformed.append(0)
                elif line == 7:
                    transformed.append(1)
                elif line == 8:
                    transformed.append(0)
                else:
                    raise ValueError(f"Invalid line value: {line}. Must be 6, 7, 8, or 9.")
            return transformed

        def bits_to_octant_block(bits_top_to_bottom):
            # bits: list of 6, 1=yang(solid), 0=yin(broken), top->bottom
            rows = []
            for i in (0, 2, 4):
                top = bits_top_to_bottom[i]
                bot = bits_top_to_bottom[i + 1]
                if top == 1 and bot == 1:
                    mid = OCT_FULL
                elif top == 1 and bot == 0:
                    mid = OCT_TOP
                elif top == 0 and bot == 1:
                    mid = OCT_BOTTOM
                else:
                    mid = OCT_EMPTY
                rows.append(f"{OCT_FULL}{OCT_FULL}{mid}{OCT_FULL}{OCT_FULL}")
            return rows

        def lines_to_octant_block(lines_top_to_bottom):
            # lines are 6/7/8/9 top->bottom, convert to bits then to octants
            bits = []
            for v in lines_top_to_bottom:
                if v in (6, 8, 0):
                    bits.append(0)
                elif v in (7, 9, 1):
                    bits.append(1)
                else:
                    raise ValueError(f"Invalid line value: {v}")
            return bits_to_octant_block(bits)

        def draw_hexagram(lines, text):
            if len(lines) != 6:
                raise ValueError("Exactly 6 lines are required to form a hexagram.")
            # lines is top->bottom (random_lines order)
            original_bits = build_hexagram(lines)
            has_changing = any(l in (6, 9) for l in lines)
            transformed_bits = transform_lines(lines)
            hex1 = bits_to_octant_block(original_bits)
            hex2 = bits_to_octant_block(transformed_bits)

            if has_changing:
                text_wrapped = textwrap.wrap(text, 46)
                max_lines = max(3, len(text_wrapped))

                def pad(lst, n):
                    return lst + [''] * (n - len(lst))

                h1_padded = pad(hex1, max_lines)
                h2_padded = pad(hex2, max_lines)
                tw_padded = pad(text_wrapped, max_lines)

                out_lines = []
                for i in range(max_lines):
                    left = h1_padded[i].ljust(5)
                    mid = tw_padded[i].ljust(50)
                    right = h2_padded[i]
                    out_lines.append(f"{left} {mid} {right}")
                return '\n'.join(out_lines)
            else:
                text_wrapped = textwrap.wrap(text, 62)
                max_lines = max(3, len(text_wrapped))

                def pad(lst, n):
                    return lst + [''] * (n - len(lst))

                h1_padded = pad(hex1, max_lines)
                tw_padded = pad(text_wrapped, max_lines)

                out_lines = []
                for i in range(max_lines):
                    left = h1_padded[i].ljust(5)
                    mid = tw_padded[i]
                    out_lines.append(f"{left} {mid}")
                return '\n'.join(out_lines)

        def monospace(text):
            font = kv.get('interpretation_text2art_font', default='bold_script').unwrap()
            return text;
            return text2art(text, font=font)

        def monospace_old(text):
            def to_mono(c):
                if 'a' <= c <= 'z':
                    return chr(0x1d670 + ord(c) - ord('a'))
                if 'A' <= c <= 'Z':
                    return chr(0x1d670 + ord(c.lower()) - ord('a'))
                if '0' <= c <= '9':
                    return chr(0x1d7f6 + ord(c) - ord('0'))
                return c
            text = re.sub(r'Hexagram \d{1,2}', lambda m: ''.join(to_mono(c) for c in m.group(0)), text)
            text = re.sub(r'"[^"]*"', lambda m: ''.join(to_mono(c) for c in m.group(0)), text)
            return text

        def interpret_hexagram(hexagram_number, hexagram_number2, meditation=None):
            transformed = hexagram_number != hexagram_number2
            prompt = f"Interpret the meaning of I ching hexagram number {hexagram_number}"
            if transformed:
                prompt += f" changing to {hexagram_number2}\n"
            else:
                prompt += " (unchanging)\n"

            if meditation:
                prompt += f"Provide a brief one or two sentence interpretation of what the hexagram or hexagram transition might mean for the following meditation: '{meditation}'\n"
                prompt += "Output only interpretation text and do not use markdown. Always bold references to Hexagram names and numbers using <b></b> tags, bolding the entire term, e.g, 'Hexagram 20', or 'Contemplation', but do not begin the interpretation by stating the change between hexagrams, this has already been made clear in a different section."
            try:
                model_name = kv.get('llm.model', default='openrouter/openai/gpt-6-luna').unwrap()
                model = llm.get_model(model_name)
                convo = llm.Conversation(model)
            except Exception as e:
                print("error getting model/conversation:", str(e))
                return ""

            try:
                response = convo.chain(
                    prompt,
                    system="You are an I Ching interpreter. Be concise, no markdown.",
                )
                return response.text()
            except Exception as e:
                print("error prompting model via chain():", str(e))
                return ""

        def main(args):
            try:
                meditation = args[0] if len(args) > 0 and args[0].strip() else None
                random_lines = get_random_integers()
                # number calc keeps original reversed logic for King Wen mapping
                rev = list(reversed(random_lines))
                initial = build_hexagram(rev)
                transformed = transform_lines(rev)
                dec1 = hexagram_to_decimal(initial)
                dec2 = hexagram_to_decimal(transformed)
                num1 = HEXAGRAM_LIST.index(dec1) + 1
                num2 = HEXAGRAM_LIST.index(dec2) + 1
                uni1 = chr(HEXAGRAM_BASE + num1)
                uni2 = chr(HEXAGRAM_BASE + num2)
                name1, desc1 = HEX_DATA.get(num1, ('', ''))
                name2, desc2 = HEX_DATA.get(num2, ('', ''))
                if num1 != num2:
                    title = f"{num1} {uni1} \"{name1}\" changing to {num2} {uni2} \"{name2}\""
                else:
                    title = f"{num1} {uni1} \"{name1}\""
                # --- HTML render via template.html + hexagram-row.html ---
                interpretation_raw = interpret_hexagram(num1, num2, meditation=meditation)
                interpretation = monospace(interpretation_raw)
                try:
                    import html as htmlmod
                    tpl = (_base / 'template.html').read_text(encoding='utf-8')
                    row_tpl = (_base / 'hexagram-row.html').read_text(encoding='utf-8')
                    def render_row(block_text, title_text, desc_text):
                        r = row_tpl
                        r = r.replace("$HEX_BLOCK", htmlmod.escape(block_text))
                        r = r.replace("$HEX_TITLE", htmlmod.escape(title_text))
                        r = r.replace("$HEX_DESC", htmlmod.escape(desc_text))
                        return r
                    hex1_rows = bits_to_octant_block(build_hexagram(random_lines))
                    hex1_block = "\n".join(hex1_rows)
                    hex1_title = f'Hexagram {num1} {uni1} "{name1}"'
                    hex1_row = render_row(hex1_block, hex1_title, desc1)
                    if num1 != num2:
                        hex2_rows = bits_to_octant_block(transform_lines(random_lines))
                        hex2_block = "\n".join(hex2_rows)
                        hex2_title = f'Hexagram {num2} {uni2} "{name2}"'
                        hex2_row = render_row(hex2_block, hex2_title, desc2)
                    else:
                        hex2_row = ""
                    medit_line = f'"{meditation}"' if meditation else f"Fortune for {nickname}"
                    interp_html = interpretation
                    stalks_line = f"{' '.join(map(str, random_lines))}"
                    filled = tpl
                    filled = filled.replace("$MEDITATION_LINE", htmlmod.escape(medit_line))
                    filled = filled.replace("$HEX1_ROW", hex1_row)
                    filled = filled.replace("$HEX2_ROW", hex2_row)
                    filled = filled.replace("$INTERPRETATION", interp_html)
                    filled = filled.replace("$STALKS", htmlmod.escape(stalks_line))
                    if not hex2_row:
                        filled = filled.replace("<tr><td></td><td></td></tr>", "")
                    else:
                        filled = filled.replace("<tr><td></td><td></td></tr>", "<tr><td></td><td><br/><i>changing to</i></td></tr><tr><td></td><td></td></tr>")
                    from html2irc import html_to_irc
                    output = html_to_irc(filled, width=80, image_options={"blocks": "all"})
                    print(output, end="")
                    result_data = {
                        "timestamp": int(time.time()),
                        "meditation": meditation,
                        "hexagram1": num1,
                        "hexagram2": num2,
                        "interpretation": interpretation_raw
                    }
                    if kv.append('results', result_data).failed:
                        print("\n \n\x0304failed to log result to commands.iching.results")
                    return
                except Exception as html_e:
                    print(f"warning: html render failed ({html_e}), falling back to text")
                    interpretation = monospace(interpretation_raw) if 'interpretation_raw' in locals() else ""
            except Exception as e:
                print(f"An error occurred: {e}")

        main(args)
