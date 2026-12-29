import llm
import subprocess
import shlex
import re
import os

class ToiletTool(llm.Toolbox):
    name = "Toilet Tool"
    pattern = r'^!toilet(?:\s+(.*))?$'
    trigger_on = ['pubmsg', 'privmsg']
    regexes = [r'!toilet', r'toilet']

    def __init__(self, event=None, args=None):
        self.event = event
        self.args = args

    def _onload(self):
        raw = ""
        if self.args and len(self.args) > 0 and self.args[0]:
            raw = self.args[0]
        print(self.run_toilet(raw))

    def run_toilet(self, raw_args: str) -> str:
        """Run toilet with safe defaults.

        Args:
            raw_args: Raw argument string after !toilet, e.g. `-f future Hello`
        """
        if not raw_args or not raw_args.strip():
            return "Usage: !toilet [options] text  (defaults: -f tinky2 --gay --irc)"
        try:
            tokens = shlex.split(raw_args, posix=True)
        except Exception:
            return "parse error: bad quoting"
        if len(tokens) > 50:
            return "too many args"
        # allowlists - block -d/--directory and -o/--output for safety
        with_val = {'-f', '--font', '-F', '--filter', '-w', '--width', '-h', '--height'}
        bool_flags = {'--gay', '--metal', '--irc', '-s', '-k', '-W', '-t', '--termwidth'}
        font_re = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.\-]{0,63}$')
        filt_re = re.compile(r'^[A-Za-z0-9_:,\-]{1,64}$')
        num_re = re.compile(r'^[0-9]{1,4}$')
        opts = []
        texts = []
        has_font = False
        has_color = False
        has_irc = False
        i = 0
        while i < len(tokens):
            t = tokens[i]
            # --opt=value form
            if '=' in t and t.startswith('-'):
                k, v = t.split('=', 1)
                if k in ('--font', '--filter', '--width', '--height', '-f', '-F', '-w', '-h'):
                    if len(v) > 64 or not v:
                        return f"blocked value: {k}"
                    if k in ('--font', '-f'):
                        if not font_re.match(v):
                            return f"blocked font: {v}"
                        has_font = True
                    elif k in ('--filter', '-F'):
                        if not filt_re.match(v):
                            return f"blocked filter: {v}"
                        if 'gay' in v or 'metal' in v:
                            has_color = True
                    else:
                        if not num_re.match(v):
                            return f"blocked number: {v}"
                    opts += [k, v]
                    i += 1
                    continue
                else:
                    return f"blocked option: {k}"
            if t in with_val:
                if i + 1 >= len(tokens):
                    return f"missing value for {t}"
                v = tokens[i+1]
                if len(v) > 64:
                    return f"blocked value: {t}"
                if t in ('-f', '--font'):
                    if not font_re.match(v):
                        return f"blocked font: {v}"
                    has_font = True
                elif t in ('-F', '--filter'):
                    if not filt_re.match(v):
                        return f"blocked filter: {v}"
                    if 'gay' in v or 'metal' in v:
                        has_color = True
                else:
                    if not num_re.match(v):
                        return f"blocked number: {v}"
                opts += [t, v]
                i += 2
                continue
            if t in bool_flags:
                if t == '--gay' or t == '--metal':
                    has_color = True
                if t == '--irc':
                    has_irc = True
                opts.append(t)
                i += 1
                continue
            if t.startswith('-'):
                return f"blocked option: {t}"
            # text token
            if len(t) > 200:
                return "text token too long"
            # strip control chars
            clean = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', t)
            if not clean:
                i += 1
                continue
            if len(clean) > 200:
                return "text token too long"
            texts.append(clean)
            i += 1
        if not texts and not opts:
            return "Usage: !toilet [options] text"
        full_text = ' '.join(texts)[:300]
        if not full_text:
            return "Usage: !toilet [options] text"
        cmd = ['toilet']
        # font dir from env, passed via -d
        font_dir = os.environ.get('FIGLET_FONT_PATH', '').strip()
        if font_dir:
            if len(font_dir) <= 256 and '..' not in font_dir and re.match(r'^[A-Za-z0-9_/.\-]+$', font_dir):
                cmd += ['-d', font_dir]
        if not has_font:
            cmd += ['-f', 'tinky2']
        if not has_color:
            cmd += ['--gay']
        if not has_irc:
            cmd += ['--irc']
        cmd += opts
        cmd += [full_text]
        try:
            p = subprocess.run(cmd, shell=False, capture_output=True, text=True, timeout=5)
        except subprocess.TimeoutExpired:
            return "toilet timed out"
        except FileNotFoundError:
            return "toilet not installed"
        except Exception:
            return "toilet error"
        out = (p.stdout or '') + (p.stderr or '' if p.returncode != 0 else '')
        out = out.strip('\n')
        if not out:
            return "(no output)"
        lines = out.splitlines()[:12]
        # truncate long lines for IRC
        lines = [l[:300] for l in lines]
        return '\n'.join(lines)

@llm.hookimpl
def register_tools(register):
    tool = ToiletTool()
    register(tool.run_toilet, "toilet")
