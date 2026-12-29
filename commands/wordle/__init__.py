import llm
import math
import random
from pathlib import Path
from pyylmao.kv.backends.sqlite import KvContext
from rich.console import Console
from rich.table import Table
from rich.text import Text
C = "\x03"
GREEN = "\x0356"
YELLOW = "\x0354"
DARK_GREY = "\x0314"
BOLD = "\x02"
_GRID_BLOCK_BASE = 0x1F170
_KBD_BLOCK_BASE = 0x1F130
_VS15 = "\ufe0e"
_QWERTY_ROWS = ("QWERTYUIOP", "ASDFGHJKL", "ZXCVBNM")
_STATS_INDEX_KEY = "__index__"
_STATS_COLOURS = (40, 41, 42, 43, 44)
_STATS_CONSOLE_WIDTH = 180
_CONVERGENCE_EPOCH = 2  # convergence stats start from 0 for everyone; bump to reset again
def unicode_grid_block(c):
    offset = ord(c.upper()) - ord("A")
    return chr(_GRID_BLOCK_BASE + offset) + _VS15
def unicode_kbd_block(c):
    offset = ord(c.upper()) - ord("A")
    return chr(_KBD_BLOCK_BASE + offset) + _VS15
def load_word_data(base_path):
    answers_path = base_path / "wordlist-answers.txt"
    guesses_path = base_path / "wordlist-allowed-guesses.txt"
    answers = []
    with answers_path.open("r", encoding="utf-8") as f:
        for line in f:
            w = line.strip().lower()
            if len(w) == 5 and w.isalpha():
                answers.append(w)
    if not answers:
        raise RuntimeError("No answers loaded from wordlist-answers.txt")
    allowed = set(answers)
    with guesses_path.open("r", encoding="utf-8") as f:
        for line in f:
            w = line.strip().lower()
            if len(w) == 5 and w.isalpha():
                allowed.add(w)
    return answers, allowed
def get_session_key(nickname, hostname):
    if nickname.lower().startswith("sid"):
        return nickname.lower()
    return f"{nickname}@{hostname}"
def get_stats_key(username, hostname):
    username = (username or "").strip().lower()
    hostname = (hostname or "").strip().lower()
    return username if username.startswith("uid") else hostname
def is_game_finished(state):
    return state.get("solved", False) or len(state.get("guesses", [])) >= 6
def compute_score(num_guesses):
    if num_guesses is None or num_guesses > 6 or num_guesses < 1:
        return 0.0
    return round((7 - num_guesses) * 1000.0 / 6.0, 1)
def wordle_marks(guess, secret):
    marks=["grey"]*5; used=[False]*5
    for i in range(5):
        if guess[i]==secret[i]: marks[i]="green"; used[i]=True
    for i in range(5):
        if marks[i]=="green": continue
        for j in range(5):
            if not used[j] and guess[i]==secret[j]: marks[i]="yellow"; used[j]=True; break
    return marks
def compute_new_score(guess_words, secret):
    # New: reward early convergence. Per position, cap credit at green=25 (yellow=10, green later tops up +15, never double-counted). Raw multiplied by (6-row_index) so row1 x6 .. row6 x1, scaled x4/3 => win-in-1 = 1000 max. Losses keep partial credit.
    known=[0]*5; raw=0.0
    for idx,word in enumerate(guess_words[:6]):
        mult=6-idx
        for pos,mark in enumerate(wordle_marks(word.lower(), secret.lower())):
            earned=25 if mark=="green" else 10 if mark=="yellow" else 0
            if earned>known[pos]: raw+=(earned-known[pos])*mult; known[pos]=earned
    return round(min(1000.0, raw*4.0/3.0),1)
def build_keyboard_rows(guesses):
    used = {letter.upper() for guess in guesses for letter in guess["word"]}
    rows = []
    for indent, letters in enumerate(_QWERTY_ROWS):
        keys = []
        for letter in letters:
            key = unicode_kbd_block(letter)
            if letter in used:
                key = f"{C}{DARK_GREY}{key}{C}"
            keys.append(key + " \x0f")
        rows.append((" " * indent) + "".join(keys))
    return rows
class WordleTool(llm.Toolbox):
    name = "WordleTool"
    pattern = r'^(?:!wordle\s?(.*)|([A-Z]{5}))$'
    regexes = [r"wordle", r"5-letter word game", r"guess the five letter word"]
    def __init__(self, event=None, args=None, path=None, channel=None, nickname=None, username=None, hostname=None, **kwargs):
        super().__init__()
        self.event = event
        self.args = args
        # path injection gives command dir; fallback for tool registration (no IRC event)
        self.path = Path(path) if path else Path(__file__).parent
        self.channel = channel
        self.nickname = nickname
    def _onload(self):
        if 'pizza' in self.event.nickname.lower():
            return
        try:
            self.answers, self.allowed = load_word_data(self.path)
        except Exception as exc:
            print(f"Wordle is broken: {exc}")
            return
        kv = KvContext("commands.wordle")
        self.stats_kv = KvContext("commands.wordle._stats")
        self.stats_key = get_stats_key(self.event.username, self.event.hostname)
        session_key = get_session_key(self.event.nickname, self.event.hostname)
        raw = ""
        if self.args:
            if len(self.args) >= 2:
                raw = (self.args[0] or self.args[1] or "")
            elif len(self.args) >= 1:
                raw = (self.args[0] or "")
        raw_subcommand = raw.strip() if isinstance(raw, str) else ""
        subcommand = raw_subcommand.lower()
        if subcommand == "stats" or subcommand.startswith("stats "):
            query = raw_subcommand[5:].strip()
            self.show_stats(self.stats_kv, query or None)
            return
        if subcommand == "giveup":
            self.give_up(kv, session_key)
            return
        if subcommand == "hard" or subcommand.startswith("hard "):
            self.handle_hard_command(kv, raw_subcommand[4:].strip())
            return
        if not subcommand:
            sr = kv.get(session_key)
            try:
                if sr.success and not is_game_finished(sr.expect()):
                    self.show_board(sr.expect())
                    return
            except Exception:
                pass
            self.start_new_game(kv, session_key)
            return
        if subcommand.isdigit():
            state_res = kv.get(session_key)
            try:
                if state_res.success and not is_game_finished(state_res.expect()):
                    self.show_board(state_res.expect())
                else:
                    self.start_new_game(kv, session_key)
            except Exception:
                self.start_new_game(kv, session_key)
            return
        state_res = kv.get(session_key)
        if not state_res.success:
            if not self.start_new_game(kv, session_key, show=False):
                return
            state = kv.get(session_key).expect()
        else:
            state = state_res.expect()
            if is_game_finished(state):
                if not self.start_new_game(kv, session_key, show=False):
                    return
                state = kv.get(session_key).expect()
        guess = subcommand
        if len(guess) != 5 or not guess.isalpha():
            print("Guess must be a 5-letter word.")
            return
        guess = guess.lower()
        if guess in [g["word"] for g in state.get("guesses", [])]:
            print("You already guessed that word!")
            return
        if guess not in self.allowed:
            print(f'"{guess}" is not in the word list.')
            return
        if self.hard_mode_enabled(kv, self.stats_key):
            hard_error = self.validate_hard_guess(state, guess)
            if hard_error:
                print(hard_error)
                return
        self.process_guess(kv, session_key, state, guess)
    def get_secret(self, state):
        return state.get("word", "?????")
    def hard_key(self, stats_key):
        return f"hard:{stats_key}"
    def hard_mode_enabled(self, kv, stats_key=None):
        if stats_key:
            res = kv.get([self.hard_key(stats_key)])
            if res.success:
                return res.expect() is True
        try:
            legacy = kv.get("hard", default=False).expect()
            return legacy is True
        except Exception:
            return False
    def handle_hard_command(self, kv, arg):
        a = (arg or "").strip().lower()
        if a in ("on", "enable", "enabled", "1", "true", "yes"):
            kv.set([self.hard_key(self.stats_key)], True)
            print("Hard mode ON.")
            return
        if a in ("off", "disable", "disabled", "0", "false", "no"):
            kv.set([self.hard_key(self.stats_key)], False)
            print("Hard mode OFF.")
            return
        enabled = self.hard_mode_enabled(kv, self.stats_key)
        if not a or a in ("status", "state", "?", "help"):
            print(f"Hard mode is {'ON' if enabled else 'OFF'} for you.")
            return
        print("Usage: !wordle hard on/off")
    def prefetch_storage_key(self, session_key):
        return f"__prefetch__:{session_key}"
    def prefetch_next_game(self, kv, session_key):
        word = random.choice(self.answers)
        kv.set([self.prefetch_storage_key(session_key)], {"word": word})
    def validate_hard_guess(self, state, guess):
        secret = self.get_secret(state)
        required_positions = {}
        minimum_counts = {}
        for previous in state.get("guesses", []):
            word = previous["word"]
            marks = ["grey"] * 5
            remaining = {}
            for i, letter in enumerate(secret):
                if word[i] == letter:
                    marks[i] = "green"
                    required_positions[i] = letter
                else:
                    remaining[letter] = remaining.get(letter, 0) + 1
            for i, letter in enumerate(word):
                if marks[i] == "green":
                    continue
                if remaining.get(letter, 0) > 0:
                    marks[i] = "yellow"
                    remaining[letter] -= 1
            for letter in set(word):
                matched = sum(1 for i, value in enumerate(word) if value == letter and marks[i] != "grey")
                minimum_counts[letter] = max(minimum_counts.get(letter, 0), matched)
        for position, letter in required_positions.items():
            if guess[position] != letter:
                return f'Hard mode: position {position + 1} must be "{letter.upper()}".'
        for letter, minimum in minimum_counts.items():
            count = guess.count(letter)
            if count < minimum:
                suffix = f" at least {minimum} times" if minimum > 1 else ""
                return f'Hard mode: guess must contain "{letter.upper()}"{suffix}.'
        return None
    def start_new_game(self, kv, session_key, show=True):
        prefetch_key = [self.prefetch_storage_key(session_key)]
        prefetched_res = kv.get(prefetch_key)
        prefetched = prefetched_res.expect() if prefetched_res.success else None
        if prefetched_res.success:
            kv.delete(prefetch_key)
        word = None
        if isinstance(prefetched, dict):
            candidate = prefetched.get("word")
            if isinstance(candidate, str) and candidate in self.allowed:
                word = candidate.lower()
        if word is None:
            word = random.choice(self.answers)
        state = {"word": word, "guesses": [], "solved": False}
        kv.set(session_key, state)
        if show:
            print(f"New Wordle! 6 guesses. !wordle <word> to guess.")
            self.print_board(state)
        return True
    def print_board(self, state):
        secret = self.get_secret(state)
        guesses = state.get("guesses", [])
        grid_rows = [self.build_display(g["word"], secret) for g in guesses]
        grid_rows.extend(["⬛⬛⬛⬛⬛"] * (6 - len(grid_rows)))
        keyboard_rows = build_keyboard_rows(guesses)
        for i, row in enumerate(grid_rows):
            keyboard = f"   {keyboard_rows[i]}" if i < len(keyboard_rows) else ""
            print(f"{BOLD}{row}{BOLD}{keyboard}")
    def show_board(self, state):
        guesses = state.get("guesses", [])
        remaining = 6 - len(guesses)
        self.print_board(state)
        if state.get("solved", False):
            score = compute_score(len(guesses))
            new_score = compute_new_score([g["word"] for g in guesses], self.get_secret(state))
            print(f"Solved in {len(guesses)}/6! {self.get_secret(state)} — Score: {score:.0f} | Convergence: {new_score:.0f}")
        elif remaining == 0:
            new_score = compute_new_score([g["word"] for g in guesses], self.get_secret(state))
            print(f"Game over! The word was: {self.get_secret(state)} — Score: 0 | Convergence: {new_score:.0f}")
    def build_display(self, guess, secret):
        result = [""] * 5
        used = [False] * 5
        blocks = [unicode_grid_block(c) for c in guess]
        for i in range(5):
            if guess[i] == secret[i]:
                result[i] = f"{GREEN}{blocks[i]} {C}"
                used[i] = True
        for i in range(5):
            if result[i]:
                continue
            found = False
            for j in range(5):
                if not used[j] and guess[i] == secret[j]:
                    result[i] = f"{YELLOW}{blocks[i]} {C}"
                    used[j] = True
                    found = True
                    break
            if not found:
                result[i] = f"{DARK_GREY}{blocks[i]} {C}"
        return "".join(result)
    def process_guess(self, kv, session_key, state, guess):
        secret = self.get_secret(state)
        state["guesses"].append({"word": guess})
        solved = guess == secret
        state["solved"] = solved
        num_guesses = len(state["guesses"])
        game_over = solved or num_guesses >= 6
        kv.set(session_key, state)
        self.print_board(state)
        score = compute_score(num_guesses) if solved else 0.0
        new_score = compute_new_score([g["word"] for g in state["guesses"]], secret)
        if solved:
            self.update_stats(self.stats_kv, self.stats_key, self.event.nickname, num_guesses, secret, score, new_score)
            print(f"Solved in {num_guesses}/6! {secret} — Score: {score:.0f} | Convergence: {new_score:.0f}")
        elif game_over:
            self.update_stats(self.stats_kv, self.stats_key, self.event.nickname, None, secret, 0.0, new_score, guess_count=num_guesses)
            print(f"Game over! The word was: {secret} — Score: 0 | Convergence: {new_score:.0f}")
        if game_over:
            self.prefetch_next_game(kv, session_key)
    def default_stats(self):
        return {"played": 0, "won": 0, "streak": 0, "max_streak": 0, "dist": {"1": 0, "2": 0, "3": 0, "4": 0, "5": 0, "6": 0}, "score_total": 0.0, "best_score": 0.0, "best_score_word": None, "best_score_guesses": None, "last_nickname": None, "new_score_total": 0.0, "best_new_score": 0.0, "best_new_score_word": None, "best_new_score_guesses": None, "last_new_score": 0.0, "new_score_played": 0, "new_score_epoch": 0, "last_new_current": False}
    def normalize_stats(self, value):
        defaults = self.default_stats()
        stats = value if isinstance(value, dict) else {}
        for key, default in defaults.items():
            if key not in stats:
                stats[key] = dict(default) if isinstance(default, dict) else default
        if not isinstance(stats.get("dist"), dict):
            stats["dist"] = dict(defaults["dist"])
        for i in range(1, 7):
            stats["dist"].setdefault(str(i), 0)
        if stats.get("new_score_epoch") != _CONVERGENCE_EPOCH:
            # Convergence is entirely separate from classic: start from 0 for
            # everyone. Never seed/derive it from classic score or dist, and
            # discard any totals accumulated under a previous epoch.
            stats["new_score_total"] = 0.0
            stats["best_new_score"] = 0.0
            stats["best_new_score_word"] = None
            stats["best_new_score_guesses"] = None
            stats["last_new_score"] = 0.0
            stats["new_score_played"] = 0
            stats["last_new_current"] = False
            stats["new_score_epoch"] = _CONVERGENCE_EPOCH
        return stats
    def merge_stat_dicts(self, a, b):
        x=self.normalize_stats(dict(a));y=self.normalize_stats(dict(b));z=self.default_stats()
        z["played"]=x.get("played",0)+y.get("played",0)
        z["won"]=x.get("won",0)+y.get("won",0)
        z["streak"]=max(x.get("streak",0),y.get("streak",0))
        z["max_streak"]=max(x.get("max_streak",0),y.get("max_streak",0))
        z["dist"]={str(i):int(x.get("dist",{}).get(str(i),0))+int(y.get("dist",{}).get(str(i),0)) for i in range(1,7)}
        z["score_total"]=float(x.get("score_total",0.0))+float(y.get("score_total",0.0))
        z["new_score_total"]=float(x.get("new_score_total",0.0))+float(y.get("new_score_total",0.0));z["new_score_played"]=int(x.get("new_score_played",0))+int(y.get("new_score_played",0));z["new_score_epoch"]=_CONVERGENCE_EPOCH
        bnx,bny=float(x.get("best_new_score",0.0)),float(y.get("best_new_score",0.0));bestn=x if bnx>=bny else y
        z["best_new_score"]=max(bnx,bny);z["best_new_score_word"]=bestn.get("best_new_score_word");z["best_new_score_guesses"]=bestn.get("best_new_score_guesses")
        bx,by=float(x.get("best_score",0.0)),float(y.get("best_score",0.0));best=x if bx>=by else y
        z["best_score"]=max(bx,by);z["best_score_word"]=best.get("best_score_word");z["best_score_guesses"]=best.get("best_score_guesses")
        z["last_nickname"]=x.get("last_nickname") or y.get("last_nickname")
        lw=x if x.get("last_win_word") else y
        z["last_win_word"]=lw.get("last_win_word");z["last_win_guesses"]=lw.get("last_win_guesses");z["last_score"]=lw.get("last_score",0.0);z["last_new_score"]=lw.get("last_new_score",0.0);z["last_new_current"]=bool(lw.get("last_new_current", False))
        return z
    def load_all_stats_merged(self, kv):
        g={};o=[]
        for k,s in self.load_all_stats(kv):
            n=str(s.get("last_nickname") or k).strip().lower() or str(k).lower()
            if n not in g:g[n]=[k,s,[k]];o.append(n)
            else:g[n][1]=self.merge_stat_dicts(g[n][1],s);g[n][2].append(k)
        return [(g[n][0],g[n][1],g[n][2]) for n in o]
    def get_stats_index(self, kv):
        index_res = kv.get([_STATS_INDEX_KEY])
        if not index_res.success:
            return []
        index = index_res.expect()
        if not isinstance(index, list):
            return []
        return [key for key in index if isinstance(key, str) and key != _STATS_INDEX_KEY]
    def update_stats(self, kv, stats_key, nickname, num_guesses, word, score, new_score=None, guess_count=None):
        stats_res = kv.get([stats_key])
        stats = self.normalize_stats(stats_res.expect() if stats_res.success else {})
        stats["last_nickname"] = nickname
        stats["played"] = stats.get("played", 0) + 1
        if num_guesses is not None:
            stats["won"] = stats.get("won", 0) + 1
            stats["streak"] = stats.get("streak", 0) + 1
            if stats["streak"] > stats.get("max_streak", 0):
                stats["max_streak"] = stats["streak"]
            stats["dist"][str(num_guesses)] = stats.get("dist", {}).get(str(num_guesses), 0) + 1
            stats["score_total"] = stats.get("score_total", 0.0) + score
            if score > stats.get("best_score", 0.0):
                stats["best_score"] = score
                stats["best_score_word"] = word
                stats["best_score_guesses"] = num_guesses
            stats["last_win_word"] = word
            stats["last_win_guesses"] = num_guesses
            stats["last_score"] = score
        else:
            stats["streak"] = 0
            stats["last_score"] = 0.0
        if new_score is not None:
            new_score = float(new_score)
            stats["new_score_total"] = stats.get("new_score_total", 0.0) + new_score
            stats["new_score_played"] = stats.get("new_score_played", 0) + 1
            stats["new_score_epoch"] = _CONVERGENCE_EPOCH
            stats["last_new_current"] = True
            if new_score > stats.get("best_new_score", 0.0):
                stats["best_new_score"] = new_score
                stats["best_new_score_word"] = word
                stats["best_new_score_guesses"] = guess_count if guess_count is not None else num_guesses
            stats["last_new_score"] = new_score
        kv.set([stats_key], stats)
        index = self.get_stats_index(kv)
        if stats_key not in index:
            index.append(stats_key)
            kv.set([_STATS_INDEX_KEY], index)
    def load_all_stats(self, kv):
        users = []
        for key in self.get_stats_index(kv):
            stats_res = kv.get([key])
            if not stats_res.success:
                continue
            stats = self.normalize_stats(stats_res.expect())
            if stats.get("played", 0) > 0:
                users.append((key, stats))
        return users
    def stats_values(self, stats):
        played = stats.get("played", 0)
        won = stats.get("won", 0)
        return {"played": float(played), "won": float(won), "win_pct": (won / played * 100.0) if played else 0.0, "streak": float(stats.get("streak", 0)), "max_streak": float(stats.get("max_streak", 0)), "avg_score": (stats.get("score_total", 0.0) / played) if played else 0.0, "best_score": float(stats.get("best_score", 0.0)), "avg_new_score": (stats.get("new_score_total", 0.0) / stats.get("new_score_played", 0)) if stats.get("new_score_played", 0) else 0.0, "new_played": float(stats.get("new_score_played", 0)), "best_new_score": float(stats.get("best_new_score", 0.0))}
    def scale_stat_colour(self, value, values):
        finite_values = [float(item) for item in values if math.isfinite(float(item))]
        if not finite_values or not math.isfinite(float(value)):
            return _STATS_COLOURS[len(_STATS_COLOURS) // 2]
        low = min(finite_values)
        high = max(finite_values)
        if high == low:
            return _STATS_COLOURS[len(_STATS_COLOURS) // 2]
        if value <= low:
            return _STATS_COLOURS[0]
        if value >= high:
            return _STATS_COLOURS[-1]
        position = (float(value) - low) / (high - low)
        index = round(position * (len(_STATS_COLOURS) - 1))
        return _STATS_COLOURS[max(0, min(len(_STATS_COLOURS) - 1, index))]
    def coloured_stat(self, rendered, value, values):
        colour = self.scale_stat_colour(value, values)
        return Text(str(rendered), style=f"color({colour})")
    def print_rich(self, renderable):
        console = Console(irc=True, width=_STATS_CONSOLE_WIDTH)
        output = console.render_irc(renderable).rstrip("\n")
        if output:
            print(output)
    def stats_table(self, columns):
        table = Table(box=None, show_edge=False, pad_edge=False, padding=(0, 1), header_style="bold")
        for heading, justify, width in columns:
            table.add_column(heading, justify=justify, no_wrap=True, max_width=width)
        return table
    def show_overall_stats(self, kv):
        merged = self.load_all_stats_merged(kv)
        if not merged:
            print("No stats yet. Play a game with !wordle")
            return
        summaries = [(key, stats, self.stats_values(stats)) for key, stats, _ in merged]
        metrics = (("P", "played", "int"), ("W", "won", "int"), ("WR", "win_pct", "pct"), ("S", "streak", "int"), ("MS", "max_streak", "int"), ("AS", "avg_score", "float"), ("BS", "best_score", "float"), ("AC", "avg_new_score", "float"), ("BC", "best_new_score", "float"))
        scales = {field: [summary[field] for _, _, summary in summaries] for _, field, _ in metrics}
        summaries.sort(key=lambda row: (row[2]["avg_score"], row[2]["win_pct"], row[2]["won"], row[2]["played"]), reverse=True)
        heading = Text(f"Overall Wordle stats — {len(summaries)} user(s) — ")
        heading.append("low", style="color(40)")
        heading.append(" → ")
        heading.append("high", style="color(44)")
        self.print_rich(heading)
        table = self.stats_table([("Player", "left", 24), ("P", "right", 7), ("W", "right", 7), ("WR", "right", 7), ("S", "right", 7), ("MS", "right", 7), ("AS", "right", 9), ("BS", "right", 9), ("AC", "right", 9), ("BC", "right", 9)])
        for key, stats, summary in summaries:
            nickname = str(stats.get("last_nickname") or key)
            row = [Text(nickname, style="bold", overflow="ellipsis", no_wrap=True)]
            for _, field, kind in metrics:
                value = summary[field]
                if kind == "int":
                    rendered = str(int(value))
                elif kind == "pct":
                    rendered = f"{value:.0f}%"
                else:
                    rendered = f"{value:.1f}"
                row.append(self.coloured_stat(rendered, value, scales[field]))
            table.add_row(*row)
        self.print_rich(table)
        print("P played | W won | WR win rate | S streak | MS max streak | AS avg (classic) score | BS best (classic) score | AC avg convergence | BC best convergence")
    def find_user_stats(self, kv, query):
        normalized = query.strip().lower()
        for key, stats, keys in self.load_all_stats_merged(kv):
            nick = str(stats.get("last_nickname") or "").lower()
            if normalized == nick or normalized == str(key).lower() or normalized in [str(k).lower() for k in keys]:
                return key, stats, None
        direct_res = kv.get([normalized])
        if direct_res.success and isinstance(direct_res.expect(), dict):
            return normalized, self.normalize_stats(direct_res.expect()), None
        return None, None, None
    def show_stats(self, kv, query=None):
        if not query:
            self.show_overall_stats(kv)
            return
        stats_key, stats, error = self.find_user_stats(kv, query)
        if error:
            print(error)
            return
        if stats is None or stats.get("played", 0) == 0:
            print(f'No stats found for "{query}".')
            return
        played = stats.get("played", 0)
        won = stats.get("won", 0)
        win_pct = (won / played * 100) if played > 0 else 0
        avg_score = stats.get("score_total", 0.0) / played if played > 0 else 0.0
        avg_new_score = stats.get("new_score_total", 0.0) / stats.get("new_score_played", 0) if stats.get("new_score_played", 0) else 0.0
        nickname = stats.get("last_nickname") or stats_key
        print(f"Stats for {nickname}")
        table = self.stats_table([("Metric", "left", 24), ("Value", "left", 80)])
        table.add_row("Played", str(played))
        table.add_row("Won", str(won))
        table.add_row("Win rate", f"{win_pct:.0f}%")
        table.add_row("Current streak", str(stats.get("streak", 0)))
        table.add_row("Best streak", str(stats.get("max_streak", 0)))
        table.add_row("Average score (classic)", f"{avg_score:.1f}")
        table.add_row("Best score (classic)", f"{stats.get('best_score', 0):.0f} ({stats.get('best_score_word', '?')} in {stats.get('best_score_guesses', '?')})")
        table.add_row("Convergence games", str(stats.get("new_score_played", 0)))
        table.add_row("Average convergence", f"{avg_new_score:.1f}")
        table.add_row("Best convergence", f"{stats.get('best_new_score', 0):.0f} ({stats.get('best_new_score_word', '?')} in {stats.get('best_new_score_guesses', '?')})")
        if stats.get("last_win_word"):
            conv_part = f" | convergence {stats.get('last_new_score', 0):.0f}" if stats.get("last_new_current") else ""
            table.add_row("Last win", f"{stats.get('last_win_word')} in {stats.get('last_win_guesses', '?')} — classic {stats.get('last_score', 0):.0f}{conv_part}")
        self.print_rich(table)
        dist = stats.get("dist", {})
        counts = [int(dist.get(str(i), 0)) for i in range(1, 7)]
        total_wins = sum(counts)
        distribution = self.stats_table([("Guesses", "right", 8), ("Wins", "right", 8), ("Share", "right", 8)])
        for i, count in enumerate(counts, 1):
            share = (count / total_wins * 100.0) if total_wins else 0.0
            distribution.add_row(str(i), self.coloured_stat(str(count), count, counts), self.coloured_stat(f"{share:.0f}%", count, counts))
        print("Guess distribution")
        self.print_rich(distribution)
    def give_up(self, kv, session_key):
        state_res = kv.get(session_key)
        if not state_res.success:
            print("No game in progress.")
            return
        state = state_res.expect()
        if state.get("solved", False):
            print("You already solved this one! Start a new game with !wordle")
            return
        secret = self.get_secret(state)
        guesses = state.get("guesses", [])
        new_score = compute_new_score([g["word"] for g in guesses], secret)
        self.update_stats(self.stats_kv, self.stats_key, self.event.nickname, None, secret, 0.0, new_score, guess_count=len(guesses))
        kv.delete(session_key)
        print(f"The word was: {secret} — Score: 0 | Convergence: {new_score:.0f}")
        self.prefetch_next_game(kv, session_key)
        print("Start a new game with !wordle")
    # ---- LLM tools (return strings AND print normal board to stdout; secret hidden until finished) ----
    def _ensure_word_data(self):
        if getattr(self, "answers", None) is not None and getattr(self, "allowed", None) is not None:
            return None
        try:
            self.answers, self.allowed = load_word_data(Path(self.path))
        except Exception as exc:
            print(f"Wordle is broken: {exc}")
            return f"Error: Wordle word lists failed to load: {exc}"
        return None
    def _tool_context(self, player):
        display = " ".join(str(player or "llm").split()) or "llm"
        session_key = f"tool:{display.lower().replace(' ', '_')}"
        return display, session_key, session_key
    def _tool_state_text(self, state, outcome=""):
        secret = self.get_secret(state)
        guesses = state.get("guesses", [])
        solved = bool(state.get("solved", False))
        finished = solved or len(guesses) >= 6
        lines = []
        if outcome:
            lines.append(outcome)
        if solved:
            lines.append("Status: solved.")
        elif len(guesses) >= 6:
            lines.append("Status: game over (out of guesses).")
        else:
            lines.append("Status: in progress.")
        lines.append(f"Guesses used: {len(guesses)}/6. Remaining: {max(0, 6 - len(guesses))}.")
        if guesses:
            lines.append("Feedback per guess (green=correct letter/position, yellow=letter in word elsewhere, grey=not in word):")
            symbols = {"green": "G", "yellow": "Y", "grey": "."}
            for i, entry in enumerate(guesses, 1):
                word = entry["word"]
                marks = wordle_marks(word, secret)
                pattern = "".join(symbols[m] for m in marks)
                detail = " ".join(f"{ch}:{m}" for ch, m in zip(word, marks))
                lines.append(f"{i}. {word} [{pattern}] {detail}")
        else:
            lines.append("No guesses yet.")
        if finished:
            score = compute_score(len(guesses)) if solved else 0.0
            new_score = compute_new_score([g["word"] for g in guesses], secret)
            lines.append(f"The word was: {secret} \u2014 Score: {score:.0f} | Convergence: {new_score:.0f}")
            lines.append("Call wordle_start_game to play again.")
        else:
            lines.append("Call wordle_guess with a 5-letter word to continue.")
        return "\n".join(lines)
    def wordle_start_game(self, player: str = "llm") -> str:
        """
        Start a new Wordle game for a player, or resume their unfinished game.

        Returns guesses so far with explicit green/yellow/grey feedback per
        letter and guesses remaining. The secret word is never returned
        until the game is solved, lost, or given up.

        Args:
            player: Player/session name. Use the same value on every call
                for one game (default 'llm').
        """
        if (err := self._ensure_word_data()):
            return err
        display, session_key, _ = self._tool_context(player)
        kv = KvContext("commands.wordle")
        res = kv.get(session_key)
        state = res.expect() if res.success else None
        if not isinstance(state, dict) or is_game_finished(state):
            self.start_new_game(kv, session_key, show=True)
            state = kv.get(session_key).expect()
            outcome = f"New Wordle game started for {display}. Guess a 5-letter word within 6 guesses."
        else:
            self.show_board(state)
            outcome = f"Resuming Wordle game for {display}."
        return self._tool_state_text(state, outcome)
    def wordle_guess(self, guess: str, player: str = "llm") -> str:
        """
        Make one Wordle guess and return per-letter green/yellow/grey feedback.

        Green = correct letter in correct position, yellow = letter in the
        word in a different position, grey = letter not in the word (subject
        to duplicate-letter counts). Invalid, duplicate, or word-list-rejected
        guesses do not consume a turn. If no game is in progress, a new game
        is started and this guess is applied to it. Use wordle_start_game
        first for a clean game.

        Args:
            guess: A single 5-letter word.
            player: Same player/session name used for wordle_start_game
                (default 'llm').
        """
        if (err := self._ensure_word_data()):
            return err
        display, session_key, stats_key = self._tool_context(player)
        kv = KvContext("commands.wordle")
        stats_kv = KvContext("commands.wordle._stats")
        res = kv.get(session_key)
        state = res.expect() if res.success else None
        prefix = ""
        if not isinstance(state, dict):
            self.start_new_game(kv, session_key, show=False)
            state = kv.get(session_key).expect()
            prefix = "No game was in progress, so a new game was started before applying this guess.\n"
        elif is_game_finished(state):
            self.show_board(state)
            return self._tool_state_text(state, prefix + "This game is already finished; guess not applied.")
        word = str(guess or "").strip().lower()
        if len(word) != 5 or not word.isalpha():
            print("Guess must be a 5-letter word.")
            return f"Error: guess must be a 5-letter word, got {guess!r}. Guess not consumed; call wordle_get_status to continue."
        if word in [g["word"] for g in state.get("guesses", [])]:
            print("You already guessed that word!")
            return f"Error: '{word}' was already guessed. Guess not consumed; call wordle_get_status to continue."
        if word not in self.allowed:
            print(f'"{word}" is not in the word list.')
            return f"Error: '{word}' is not in the word list. Guess not consumed; call wordle_get_status to continue."
        if self.hard_mode_enabled(kv, stats_key):
            hard_error = self.validate_hard_guess(state, word)
            if hard_error:
                print(hard_error)
                return f"Error: {hard_error} Guess not consumed; call wordle_get_status to continue."
        secret = self.get_secret(state)
        state.setdefault("guesses", []).append({"word": word})
        solved = word == secret
        state["solved"] = solved
        num = len(state["guesses"])
        game_over = solved or num >= 6
        kv.set(session_key, state)
        outcome = "Correct!" if solved else "Guess recorded."
        if game_over:
            new_score = compute_new_score([g["word"] for g in state["guesses"]], secret)
            score = compute_score(num) if solved else 0.0
            self.update_stats(stats_kv, stats_key, display, num if solved else None, secret, score, new_score, guess_count=num)
            self.prefetch_next_game(kv, session_key)
            outcome += f" Finished in {num}/6 guesses."
        self.show_board(state)
        return self._tool_state_text(state, prefix + outcome)
    def wordle_get_status(self, player: str = "llm") -> str:
        """
        Get the current Wordle state for a player without making a guess.

        Returns all previous guesses with green/yellow/grey feedback and
        guesses remaining, or says no game is in progress.

        Args:
            player: Same player/session name used for wordle_start_game
                (default 'llm').
        """
        display, session_key, _ = self._tool_context(player)
        kv = KvContext("commands.wordle")
        res = kv.get(session_key)
        state = res.expect() if res.success else None
        if not isinstance(state, dict):
            print("No game in progress.")
            return f"No Wordle game in progress for {display}. Call wordle_start_game to start one."
        self.show_board(state)
        return self._tool_state_text(state, f"Current Wordle game for {display}.")
    def wordle_give_up(self, player: str = "llm") -> str:
        """
        Give up the current Wordle game, reveal the secret word, and record
        the game as played/lost for the player.

        Args:
            player: Same player/session name used for wordle_start_game
                (default 'llm').
        """
        if (err := self._ensure_word_data()):
            return err
        display, session_key, stats_key = self._tool_context(player)
        kv = KvContext("commands.wordle")
        res = kv.get(session_key)
        state = res.expect() if res.success else None
        if not isinstance(state, dict):
            print("No game in progress.")
            return f"No Wordle game in progress for {display}. Call wordle_start_game to start one."
        if state.get("solved", False):
            print("You already solved this one! Start a new game with !wordle")
            return self._tool_state_text(state, "You already solved this one.")
        secret = self.get_secret(state)
        guesses = state.get("guesses", [])
        new_score = compute_new_score([g["word"] for g in guesses], secret)
        self.update_stats(KvContext("commands.wordle._stats"), stats_key, display, None, secret, 0.0, new_score, guess_count=len(guesses))
        kv.delete(session_key)
        self.prefetch_next_game(kv, session_key)
        print(f"The word was: {secret} \u2014 Score: 0 | Convergence: {new_score:.0f}")
        print("Start a new game with !wordle")
        return f"Gave up. The word was: {secret} \u2014 Score: 0 | Convergence: {new_score:.0f}\nCall wordle_start_game to play again."
@llm.hookimpl
def register_tools(register):
    tools = WordleTool()
    register(tools.wordle_start_game, "wordle_start_game")
    register(tools.wordle_guess, "wordle_guess")
    register(tools.wordle_get_status, "wordle_get_status")
    register(tools.wordle_give_up, "wordle_give_up")
