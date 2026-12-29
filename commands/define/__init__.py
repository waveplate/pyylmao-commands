import llm

import requests
from pyylmao.helpers import md2irc

class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'^!define (.+)$'

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        args = self.args
        channel = self.event.channel if self.event else ''
        nickname = self.event.nickname if self.event else ''
        username = self.event.username if self.event else ''
        hostname = self.event.hostname if self.event else ''

        word = args[0].strip().lower()
        url = f"https://api.dictionaryapi.dev/api/v2/entries/en/{word}"
        try:
            resp = requests.get(url, timeout=5)
            if resp.status_code == 200:
                data = resp.json()
                if data:
                    entry = data[0]
                    w = entry.get('word', word)
                    phonetic = entry.get('phonetic', '')
                    meanings = entry.get('meanings', [])

                    md = f"\x031,0**{w}**"
                    if phonetic:
                        md += f" {phonetic}"
                    md += "\n\n---\n\n"

                    for i, meaning in enumerate(meanings[:3], 1):
                        pos = meaning.get('partOfSpeech', 'unknown')
                        md += f"## _{pos.title()}_\n"

                        defs = meaning.get('definitions', [])
                        for defi in defs[:3]:
                            definition = defi.get('definition', '')
                            md += f"- **{definition}**\n"

                            example = defi.get('example', '')
                            if example:
                                md += f"_Example:_ {example}\n"

                    irc_text = md2irc(md, term_width=100, use_figlet=False, text_fg="", inline_code_text2art_style="text").decode("utf-8")
                    print(irc_text.replace("\n\n", "\n").strip("\n"))
                else:
                    print(f"No definition found for '{word}'.")
            else:
                print(f"'{word}' not found in dictionary.")
        except Exception as e:
            print(f"Error looking up '{word}': {str(e)}")

