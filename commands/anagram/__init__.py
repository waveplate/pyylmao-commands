import argparse
import math
import os
import re
import shlex
import string
import tempfile
import time
import uuid
from collections import defaultdict
from itertools import permutations
from pathlib import Path
from typing import List, Optional

import anagram_rs
import llm
from pyylmao.config import BASE_DIR
from pyylmao.kv.backends.sqlite import KvContext

WORDLISTS = {'usa': 'usa', 'frequency': 'wordsbyfrequency'}
FREQUENCY_REF = 'wordsbyfrequency'
kv = KvContext('commands.anagram')


def visible_length(text):
    text = re.sub(r'\x02|\x0f|\x16|\x1f|\x1d|\x1e', '', text)
    return len(re.sub(r'\x03(?:\d{1,2}(?:,\d{1,2})?)?', '', text))


def pad_to_visual_width(text, width, center=False):
    pad = max(0, width - visible_length(text))
    if center:
        return ' ' * (pad // 2) + text + ' ' * (pad - pad // 2)
    return text + ' ' * pad


def colour_for(word):
    colors = ['02', '03', '04', '05', '06', '07', '09', '10', '11', '12', '13']
    return colors[sum((ord(c) * 31 ** i for i, c in enumerate(word))) % len(colors)]


def format_entry(res, width, colour=False):
    prefix = f"\x0303[\x02{res['score']:5.2f}\x02\x0303] \x0f"
    limit = width - visible_length(prefix)
    words, used = [], 0
    for word in res['words']:
        extra = len(word) + (1 if words else 0)
        if used + extra > limit:
            break
        words.append(f"\x03{colour_for(word)}{word}\x0f" if colour else word)
        used += extra
    return pad_to_visual_width(prefix + ' '.join(words), width)


def print_section(count, entries, width, colour):
    if not entries:
        return
    cols = 4
    rows = math.ceil(len(entries) / cols)
    header = f"\x02\x0300--- {count} Word Anagrams ---\x0f"
    print(pad_to_visual_width(header, cols * width, center=True))
    for row in range(rows):
        print(''.join(format_entry(entries[c * rows + row], width, colour)
                      for c in range(cols) if c * rows + row < len(entries)))


def format_section_plain(count, entries):
    # Plain-text version for LLM tool returns (no IRC codes).
    if not entries:
        return ""
    lines = [f"--- {count} Word Anagrams ---"]
    for e in entries:
        lines.append(f"[{e['score']:.2f}] {' '.join(e['words'])}")
    return "\n".join(lines)


def default_max_words(phrase: str) -> int:
    letters = len(re.sub(r'[^A-Za-z]', '', phrase or ''))
    if not letters:
        return 1
    return max(4, min(4, math.ceil(letters / 3)))


class Command(llm.Toolbox):
    name = "Anagram Solver"
    class_name = 'Command'
    pattern = r'^!anagram (.+)$'
    trigger_on = 'pubmsg'
    match_field = 'text'
    regexes = [r'anagram', r'unscramble', r'anagrams', r'word scramble']

    def __init__(self, event=None, args=None, path=None, channel=None, nickname=None, username=None, hostname=None, **kwargs):
        super().__init__()
        self.event = event
        self.args = args
        # path injection gives command dir; fallback for tool registration
        self.path = Path(path) if path else Path(__file__).parent
        self.channel = channel
        self.nickname = nickname

    def _onload(self):
        raw = self.args[0] if self.args else ""
        out = self._run_cli(raw, colour=False)
        # _run_cli returns single string; print line-by-line for IRC
        for line in out.splitlines():
            print(line)

    def anagram(
        self,
        phrase: str,
        max_words: Optional[int] = None,
        min_words: int = 1,
        min_length: int = 2,
        max_length: int = 30,
        timeout: float = 30.0,
        top: int = 100,
        include: str = "",
        exclude: str = "",
        regexp: str = "",
    ) -> str:
        """
        Solve anagrams for a phrase and return top plain-text results.

        Args:
            phrase: Phrase to anagram (e.g. `listen`).
            max_words: Maximum words per solution (default min(4, ceil(letters/3))).
            min_words: Minimum words per solution.
            min_length: Minimum word length.
            max_length: Maximum word length.
            timeout: Solver timeout in seconds.
            top: Max results per word-count group (default 100).
            include: Space-separated words that must appear.
            exclude: Space-separated words to exclude.
            regexp: Optional regex solutions must match.
        """
        if max_words is None:
            max_words = default_max_words(phrase)
        if min_words > max_words:
            min_words = max_words
        return self._run_solver(
            phrase=phrase,
            wordlist_opt='usa',
            min_words=min_words,
            max_words=max_words,
            min_length=min_length,
            max_length=max_length,
            timeout=timeout,
            max_solutions=1000000,
            freq=1000000,
            mode='average',
            linguistic=False,
            cache=True,
            exhaustive=False,
            no_consonants=True,
            top=top,
            colour=False,
            include=include.split() if include else None,
            exclude=exclude.split() if exclude else None,
            extra_words=None,
            regexp=regexp or None,
            both=False,
            plain=True,
        )

    def _run_cli(self, raw: str, colour: bool = False) -> str:
        parser = argparse.ArgumentParser(prog='!anagram')
        parser.add_argument('phrase')
        parser.add_argument('-W', '--wordlist', default='usa')
        parser.add_argument('-w', '--min-words', type=int, default=1)
        parser.add_argument('-m', '--max-words', type=int, default=None)
        parser.add_argument('-l', '--min-length', type=int, default=2)
        parser.add_argument('-L', '--max-length', type=int, default=30)
        parser.add_argument('-t', '--timeout', type=float, default=30.0)
        parser.add_argument('-s', '--max-solutions', type=int, default=1000000)
        parser.add_argument('-f', '--freq', type=int, default=1000000)
        parser.add_argument('-M', '--mode', default='average', choices=['average', 'word', 'adjusted'])
        parser.add_argument('-G', '--linguistic', action='store_true')
        parser.add_argument('-c', '--cache', action='store_true', default=True)
        parser.add_argument('-x', '--exhaustive', action='store_true')
        parser.add_argument('-y', '--no-consonants', action='store_true', default=True)
        parser.add_argument('-p', '--permutations', action='store_true')
        parser.add_argument('-P', '--all-permutations', action='store_true')
        parser.add_argument('--perm-limit', type=int, default=500000)
        parser.add_argument('--regexp')
        parser.add_argument('-T', '--top', type=int, default=100)
        parser.add_argument('-H', '--colour', action='store_true')
        parser.add_argument('-i', '--include', nargs='+')
        parser.add_argument('-e', '--exclude', nargs='+')
        parser.add_argument('-X', '--extra-words', nargs='+')
        parser.add_argument('--both', action='store_true')
        try:
            opts = parser.parse_args(shlex.split(raw))
        except SystemExit:
            return "Usage: !anagram <phrase> [-m max-words] [-w min-words] [-t timeout] [-T top]"
        if opts.max_words is None:
            opts.max_words = default_max_words(opts.phrase)
        if opts.min_words > opts.max_words:
            opts.min_words = opts.max_words
        return self._run_solver(
            phrase=opts.phrase, wordlist_opt=opts.wordlist,
            min_words=opts.min_words, max_words=opts.max_words,
            min_length=opts.min_length, max_length=opts.max_length,
            timeout=opts.timeout, max_solutions=opts.max_solutions,
            freq=opts.freq, mode=opts.mode, linguistic=opts.linguistic,
            cache=opts.cache, exhaustive=opts.exhaustive,
            no_consonants=opts.no_consonants, top=opts.top,
            colour=opts.colour or colour, include=opts.include,
            exclude=opts.exclude, extra_words=opts.extra_words,
            regexp=opts.regexp, both=opts.both, plain=False,
            do_perms=(opts.permutations, opts.all_permutations, opts.perm_limit),
        )

    def _run_solver(self, phrase, wordlist_opt='usa', min_words=1, max_words=None,
                    min_length=2, max_length=30, timeout=30.0, max_solutions=1000000,
                    freq=1000000, mode='average', linguistic=False, cache=True,
                    exhaustive=False, no_consonants=True, top=100, colour=False,
                    include=None, exclude=None, extra_words=None, regexp=None,
                    both=False, plain=False, do_perms=(False, False, 500000)) -> str:
        if max_words is None:
            max_words = default_max_words(phrase)
        if min_words > max_words:
            min_words = max_words
        assets = self.path / 'wordlists'
        now = int(time.time())
        try:
            if kv.get('in_progress', default=False).expect() and now - kv.get('last_request', default=0).expect() < 300:
                return 'wait for scan in progress to complete'
        except Exception:
            pass
        kv.set('last_request', now)
        kv.set('in_progress', True)
        temp_path = None
        try:
            wordlist = assets / WORDLISTS.get(wordlist_opt, 'usa')
            freq_path = assets / FREQUENCY_REF
            if both:
                words = set()
                for p in (wordlist, freq_path):
                    if p.exists():
                        words.update(p.read_text(encoding='utf-8', errors='ignore').splitlines())
                tmp = tempfile.NamedTemporaryFile(mode='w', suffix='.txt', delete=False, encoding='utf-8')
                tmp.write('\n'.join(sorted(words)))
                tmp.close()
                temp_path = tmp.name
                wordlist = Path(temp_path)

            solver = anagram_rs.AnagramSolver.from_file(path=str(wordlist))
            if freq_path.exists():
                solver.set_freq(freq_path.read_text(encoding='utf-8', errors='ignore'))
            for w in (extra_words or []) + (include or []):
                solver.add_words(w)
            blacklist = []
            for item in exclude or []:
                blacklist.extend(item.split())
            for part in phrase.split():
                clean = part.strip().lower().translate(str.maketrans('', '', string.punctuation))
                if clean and clean not in blacklist:
                    blacklist.append(clean)
            min_score = 10.0 - math.log10(max(freq, 1)) if freq < 1000000 else None
            results = solver.solve(phrase=phrase, min_words=min_words, max_words=max_words,
                min_word_len=min_length, max_word_len=max_length,
                pos_reg=[regexp] if regexp else None, inc=include, exc=blacklist,
                max_sols=max_solutions, timeout=timeout, min_score=min_score, mode=mode,
                linguistic=linguistic, cache=cache, exhaustive=exhaustive,
                no_consonants=no_consonants, score=True)
            if not results:
                return 'No solutions found.'

            perms, all_perms, perm_limit = do_perms
            solved = []
            for result in results:
                words = result['words'] if isinstance(result, dict) else result
                score = result.get('score', 0.0) if isinstance(result, dict) else 0.0
                variants = permutations(words) if perms else [words]
                for variant in variants:
                    variant = list(variant)
                    solved.append({'text': ' '.join(variant), 'score': score,
                                   'word_count': len(variant), 'words': variant})
                    if perms and perm_limit and len(solved) >= perm_limit:
                        break
                if perms and perm_limit and len(solved) >= perm_limit:
                    break
            if perms and not all_perms:
                best = {}
                for r in solved:
                    key = tuple(sorted(r['words']))
                    if key not in best or r['score'] > best[key]['score']:
                        best[key] = r
                solved = list(best.values())
            solved.sort(key=lambda r: (r['word_count'], -r['score']))
            grouped = defaultdict(list)
            for r in solved:
                grouped[r['word_count']].append(r)

            width = len(phrase) + 14
            lines: List[str] = []
            if plain:
                for count in sorted(grouped):
                    lines.append(format_section_plain(count, grouped[count][:top]))
            else:
                # capture IRC formatted sections as text
                cols = 4
                for count in sorted(grouped):
                    entries = grouped[count][:top]
                    if not entries:
                        continue
                    rows = math.ceil(len(entries) / cols)
                    header = f"\x02\x0300--- {count} Word Anagrams ---\x0f"
                    lines.append(pad_to_visual_width(header, cols * width, center=True))
                    for row in range(rows):
                        lines.append(''.join(format_entry(entries[c * rows + row], width, colour)
                                            for c in range(cols) if c * rows + row < len(entries)))

            base_url = kv.get('base_url', default='').expect()
            if base_url:
                www_root = Path(kv.get('www_root', default=str(BASE_DIR / 'www')).expect(str))
                try:
                    www_root.mkdir(parents=True, exist_ok=True)
                    filename = f'anagram_{uuid.uuid4().hex}.txt'
                    with (www_root / filename).open('w', encoding='utf-8') as output:
                        for r in solved:
                            output.write(f"[{r['score']:.4f}] ({r['word_count']} words) {r['text']}\n")
                    lines.append(f"\nWrote {len(solved)} anagrams to: {base_url.format(filename=filename)}")
                except Exception:
                    pass
            return "\n".join(lines).strip() or 'No solutions found.'
        except Exception as exc:
            return f"Error: anagram failed: {exc}"
        finally:
            kv.set('in_progress', False)
            if temp_path:
                try:
                    os.unlink(temp_path)
                except FileNotFoundError:
                    pass


@llm.hookimpl
def register_tools(register):
    tools = Command()
    register(tools.anagram, "anagram")
