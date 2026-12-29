import llm

import urbandictionary as ud
from pyylmao.helpers import md2irc
from pyylmao.kv.backends.sqlite import KvContext
import textwrap
import re

def make_quote(text, prefix=''):
    lines = text.splitlines()
    quoted_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped:
            quoted_lines.append(prefix + line.rstrip())
    if not quoted_lines:
        return ''
    return '\n'.join(quoted_lines).strip()

class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'^!(?:ud|urban) (.+)$'

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        args = self.args
        channel = self.event.channel if self.event else ''
        nickname = self.event.nickname if self.event else ''
        username = self.event.username if self.event else ''
        hostname = self.event.hostname if self.event else ''

        if not args:
            print("Usage: !ud term or !urban term")
            return

        kv = KvContext()
        #options = kv.get('md2irc.options', default={}).expect()
        options = {}
        overlay = kv.get('commands.urban.md2irc.options', default={}).expect()

        options = options | overlay

        last_word = ""
        mds = []
        query = args[0].strip()
        try:
            defs = ud.define(query)
            if not defs:
                print(f"No entries found for '{query}'")
                return
            for entry in defs[:3]:
                word = entry.word.strip() if entry.word else None

                if not word:
                    continue

                meaning = entry.definition.strip() if entry.definition else 'N/A'
                meaning = re.sub(r'\[([^\]]+)\]', r'**\1**', meaning)
                meaning_paras = [p.strip() for p in meaning.splitlines() if p.strip()]
                qmeaning = '\n'.join(textwrap.fill(p, width=78) for p in meaning_paras)
                definition_md = make_quote(qmeaning)

                example_raw = entry.example if entry.example else ''
                example_raw = re.sub(r'\[([^\]]+)\]', r'**\1**', example_raw)
                example_parts = [p.strip() for p in example_raw.splitlines() if p.strip()]
                example_filled = [textwrap.fill(part, width=74) for part in example_parts]
                example_md = ''
                if example_filled:
                    example_md = '\n'.join(f"> {ef}" for i, ef in enumerate(example_filled))

                md = ""
                if last_word.lower() != word.lower():
                    md += f"\n\n**Definitions for** `{word.upper()}`\n\n---\n"
                    last_word = word

                votes_md = f"↑ {entry.upvotes} ↓ {entry.downvotes}"
                md += f"\n{definition_md}\n&nbsp;\n{example_md}\n"
    #            md += f"\n\n{definition_md}\n\n&nbsp;\n{example_md}\n\n{votes_md}\n"
                mds.append(md)
            raw_md = '\n&nbsp;\n'.join(mds)
            out = md2irc(raw_md, **options)
            if isinstance(out, bytes):
                out = out.decode('utf-8', errors='ignore')
            print(out.replace("\n\n", "\n"))
        except Exception as e:
            print(f"Error fetching Urban Dict: {str(e)}")

