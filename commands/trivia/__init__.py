import json
import re
import html
import csv
import random
import hashlib
import llm
from pyylmao.kv.backends.sqlite import KvContext
from pyylmao.helpers import md2irc

categories = [
    "animals", "brain-teasers", "celebrities", "entertainment",
    "for-kids", "general", "geography", "history", "hobbies",
    "humanities", "literature", "movies", "music", "newest",
    "people", "rated", "religion-faith", "science-technology",
    "sports", "television", "video-games", "world"
]

def mdprint(text):
    out = md2irc(text.strip()).decode('utf-8', errors='ignore')
    print(out.strip())

def levenshtein_distance(s1, s2):
    if len(s1) < len(s2):
        return levenshtein_distance(s2, s1)
    if len(s2) == 0:
        return len(s1)
    previous_row = range(len(s2) + 1)
    for i, c1 in enumerate(s1):
        current_row = [i + 1]
        for j, c2 in enumerate(s2):
            insertions = previous_row[j + 1] + 1
            deletions = current_row[j] + 1
            substitutions = previous_row[j] + (c1 != c2)
            current_row.append(min(insertions, deletions, substitutions))
        previous_row = current_row
    return previous_row[-1]

def sanitize_key(part):
    return re.sub(r'[^a-zA-Z0-9._@-]', '_', part)

def load_questions(category, base_path=None):
    if base_path is None:
        base_path = "/usr/src/app/assets/trivia/categories"
    path = f"{base_path}/{category}.csv"
    questions = []
    try:
        with open(path, 'r', encoding='utf-8') as f:
            reader = csv.DictReader(f)
            for row in reader:
                question_text = row.get('Questions', '').strip()
                correct_answer = row.get('Correct', '').strip()
                if question_text and correct_answer:
                    questions.append({
                        'question': html.unescape(question_text),
                        'correct_answer': html.unescape(correct_answer),
                    })
    except Exception:
        pass
    return questions

def get_channel_state(kv, channel):
    state_key = f'state.{sanitize_key(channel)}'
    state = kv.get(state_key, default=None).expect()
    if state is None:
        state = {
            'category_ids': [],
            'difficulty': 'medium',
            'threshold': 0.2,
            'mode': 'dumb',
            'current_question': None,
            'correct_answer': None,
            'guesses': [],
            'last_question': None,
            'last_correct_answer': None,
            'last_winner': None,
            'last_guesses': [],
            'asked': []
        }
        kv.set(state_key, state)
        return state
    state.setdefault('asked', [])
    if 'questions' in state:
        del state['questions']
        kv.set(state_key, state)
    return state

def save_channel_state(kv, channel, state):
    state_key = f'state.{sanitize_key(channel)}'
    kv.set(state_key, state)

def get_user_stats(kv, username, hostname):
    user_key = f'stats.{sanitize_key(username)}@{sanitize_key(hostname)}'
    stats = kv.get(user_key, default={}).expect()
    return stats

def update_user_stats(kv, username, hostname, stats):
    user_key = f'stats.{sanitize_key(username)}@{sanitize_key(hostname)}'
    kv.set(user_key, stats)

def ask_new_question(kv, channel, state, questions_base=None):
    cats = state.get('category_ids', [])
    if not cats:
        cats = categories
    cat = random.choice(cats)
    questions = load_questions(cat, base_path=questions_base)
    if not questions:
        mdprint(f"**No questions for '{cat}'**")
        save_channel_state(kv, channel, state)
        return
    good_questions = [q for q in questions if 'is not' not in q['question'].lower()]
    if not good_questions:
        mdprint("**No suitable questions found.**")
        save_channel_state(kv, channel, state)
        return
    asked = state['asked']
    selected = None
    for q in good_questions:
        q_hash = hashlib.md5(q['question'].encode('utf-8')).hexdigest()
        if q_hash not in asked:
            selected = q
            asked.append(q_hash)
            break
    if selected is None:
        asked.clear()
        selected = good_questions[0]
        q_hash = hashlib.md5(selected['question'].encode('utf-8')).hexdigest()
        asked.append(q_hash)
    state['current_question'] = selected['question']
    state['correct_answer'] = selected['correct_answer']
    cat_display = cat.replace('-', ' ').title()
    mdprint(f"{state['current_question']} \x0314(*{state['difficulty']} - {cat_display}*)\x03")
    state['guesses'] = []
    save_channel_state(kv, channel, state)

def handle_dispute(kv, channel, nickname, username, hostname, state):
    if state.get('last_correct_answer') is None:
        mdprint("No recent question to dispute.")
        save_channel_state(kv, channel, state)
        return

    last_q = state['last_question']
    last_correct = state['last_correct_answer']
    last_guesses = state.get('last_guesses', [])
    last_winner = state['last_winner']

    disputer_key = f"{username}@{hostname}"
    disputer_guesses = [g for g in last_guesses if f"{g['user']}@{g['host']}" == disputer_key]
    if not disputer_guesses:
        mdprint(f"{nickname}, you didn't guess on the last question.")
        save_channel_state(kv, channel, state)
        return

    all_guesses_str = "\\n".join([f"{g['nick']}: {g['guess']}" for g in last_guesses])
    disputer_guesses_str = "\\n".join([f"- {dg['guess']}" for dg in disputer_guesses])

    prompt = f"""Question: {last_q}

Correct answer: {last_correct}

Disputer's guesses:
{disputer_guesses_str}

Context (all guesses):
{all_guesses_str}

Did the disputer provide a semantically correct answer in one of their guesses (matching {last_correct}, allowing typos, phrasing, synonyms)?

Output ONLY strict JSON:
{{"valid": bool, "answer_ref": "quote the matching guess or describe", "reasoning": "brief explanation"}}

"""

    try:
        model = llm.get_model('openrouter/qwen/qwen3.8-27b:free')
        response = model.prompt(prompt)
        json_str = response.text().strip()
        obj = json.loads(json_str)
        valid = obj['valid']
        answer_ref = obj['answer_ref']
        reasoning = obj['reasoning']

        if valid:
            w_user = last_winner['user']
            w_host = last_winner['host']
            w_stats = get_user_stats(kv, w_user, w_host)
            w_correct = w_stats.get('correct', 0)
            if w_correct > 0:
                w_stats['correct'] = w_correct - 1
                update_user_stats(kv, w_user, w_host, w_stats)
                mdprint(f"**{last_winner['nick']}**'s total now **{w_stats['correct']}**.")
            d_stats = get_user_stats(kv, username, hostname)
            d_correct = d_stats.get('correct', 0)
            d_stats['correct'] = d_correct + 1
            d_stats['nickname'] = nickname
            d_stats['username'] = username
            d_stats['hostname'] = hostname
            update_user_stats(kv, username, hostname, d_stats)
            mdprint(f"**Dispute GRANTED to {nickname}!** Matching: **{answer_ref}**. From **{last_winner['nick']}** 🎉")
            mdprint(f"**Reason:** {reasoning}")
            mdprint(f"{nickname} now **{d_stats['correct']}** total!")
            state['last_question'] = None
            state['last_correct_answer'] = None
            state['last_winner'] = None
            state['last_guesses'] = []
        else:
            mdprint(f"**Dispute DENIED for {nickname}.** {answer_ref}")
            mdprint(f"**Reason:** {reasoning}")
    except json.JSONDecodeError:
        mdprint("Dispute LLM response invalid JSON.")
    except Exception as e:
        mdprint(f"Dispute error: {str(e)}")

    save_channel_state(kv, channel, state)

class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'^(.+)$'

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        args = self.args
        channel = self.event.channel if self.event else ''
        nickname = self.event.nickname if self.event else ''
        username = self.event.username if self.event else ''
        hostname = self.event.hostname if self.event else ''

        # Resolve questions base path from command directory
        questions_base = str(self.path / 'categories')

        line = args[0]
        kv = KvContext('commands.trivia')
        state = get_channel_state(kv, channel)

        parts = re.split(r'\s+', line, flags=re.IGNORECASE)

        # ─── ANSWER MODE ───────────────────────────────────────────────
        if parts[0].lower() != '!trivia':
            if state['current_question'] is None:
                return

            user_guess = line.strip()
            guess_entry = {
                'nick': nickname,
                'user': username,
                'host': hostname,
                'guess': user_guess
            }
            state['guesses'].append(guess_entry)

            mode = state['mode']
            lev_passed = False
            match_desc = ""
            is_correct = False

            user_ans_lower = user_guess.lower().strip()
            correct_lower = state['correct_answer'].lower().strip()
            lev_dist = levenshtein_distance(user_ans_lower, correct_lower)
            max_len = max(len(user_ans_lower), len(correct_lower))
            norm_dist = lev_dist / max_len if max_len > 0 else 1.0
            thresh = state['threshold']
            lev_passed = norm_dist <= thresh
            lev_match_desc = f"(dist: {norm_dist:.2f} ≤ {thresh:.2f})"

            if mode == 'dumb':
                is_correct = lev_passed
                match_desc = lev_match_desc
            elif mode == 'smart':
                if lev_passed:
                    is_correct = True
                    match_desc = lev_match_desc
                else:
                    prompt = f'''Question: {state["current_question"]}

Correct answer: {state["correct_answer"]}

User guess: {user_guess}

Is the user guess semantically equivalent to the correct answer? Allow synonyms, rephrasing, minor typos.

Output ONLY strict JSON:
{{"correct": boolean, "explanation": "brief reason (max 100 chars)"}}
'''
                    try:
                        model = llm.get_model('openrouter/qwen/qwen3.8-27b:free')
                        response = model.prompt(prompt)
                        json_str = response.text().strip()
                        obj = json.loads(json_str)
                        is_correct = obj.get('correct', False)
                        match_desc = obj.get('explanation', 'semantically matches')[:100]
                    except Exception as e:
                        mdprint(f"**Smart LLM check failed:** {str(e)[:50]}... No match.")
                        save_channel_state(kv, channel, state)
                        return

            if is_correct:
                state['last_question'] = state['current_question']
                state['last_correct_answer'] = state['correct_answer']
                state['last_winner'] = {
                    'nick': nickname,
                    'user': username,
                    'host': hostname,
                    'guess': user_guess,
                }
                state['last_guesses'] = state['guesses'][:]
                stats = get_user_stats(kv, username, hostname)
                stats['correct'] = stats.get('correct', 0) + 1
                stats['nickname'] = nickname
                stats['username'] = username
                stats['hostname'] = hostname
                update_user_stats(kv, username, hostname, stats)
                if lev_passed:
                    mdprint(f"**Correct, {nickname}!** **{user_guess}** matches **{state['correct_answer']}** {match_desc} 🎉")
                else:
                    mdprint(f"**Correct, {nickname}!** **{user_guess}** is semantically correct! {match_desc} 🎉")
                state['current_question'] = None
                state['correct_answer'] = None
                ask_new_question(kv, channel, state, questions_base=questions_base)
            else:
                save_channel_state(kv, channel, state)
            return

        # ─── COMMAND MODE ──────────────────────────────────────────────
        cmd_parts = parts[1:]
        cmd = cmd_parts[0].lower() if cmd_parts else ''
        rest = ' '.join(cmd_parts[1:]).strip()

        if cmd == 'dispute':
            handle_dispute(kv, channel, nickname, username, hostname, state)
            return
        elif cmd == 'mode':
            mode_choice = rest.lower().strip()
            if mode_choice in ['dumb', 'smart']:
                state['mode'] = mode_choice
                mdprint(f"**Trivia mode** set to **{state['mode']}** mode.")
            else:
                mdprint("**Usage:** `!trivia mode <dumb|smart>`")
            save_channel_state(kv, channel, state)
            return
        elif cmd == 'rephrase':
            if state.get('current_question') is None:
                mdprint("No current trivia question to rephrase.")
                save_channel_state(kv, channel, state)
                return
            orig_q = state['current_question']
            correct_a = state['correct_answer']
            prompt = f"""Rewrite this trivia question to make it clearer and more straightforward for an open-ended answer game (first correct answer wins).

    Original question: {orig_q}

    Correct answer: {correct_a} (do not reveal or hint at this in the rewrite)

    Fix any grammar, confusing phrasing, ambiguities, or multiple-choice formatting if present. Make it engaging.

    Respond ONLY with the new question text, nothing else."""
            try:
                model = llm.get_model('openrouter/qwen/qwen3.8-27b:free')
                response = model.prompt(prompt)
                new_q = response.text().strip()
                new_q = re.sub(r'^["\']|["\']?$', '', new_q).strip()
                if len(new_q) < 10:
                    raise ValueError("Rephrased question too short")
                state['current_question'] = new_q
                save_channel_state(kv, channel, state)
                mdprint(f"🔄 **Rephrased question:** {new_q} \x0314(*{state['difficulty']}*)\x03")
            except Exception as e:
                mdprint(f"❌ **Rephrase failed:** {str(e)[:100]}")
            return
        elif cmd == 'categories':
            mdprint("**Available categories:**")
            for cat in sorted(categories):
                display_name = cat.replace('-', ' ').title()
                mdprint(f"- {display_name}")
            mdprint("Use `!trivia category any` or names for random/specific.")
            save_channel_state(kv, channel, state)
            return
        elif cmd == 'category':
            if not rest:
                mdprint("**Usage:** `!trivia category <names>` (comma sep e.g. `general,movies` or `any`)")
                save_channel_state(kv, channel, state)
                return
            user_cats = [c.strip().lower() for c in rest.split(',')]
            is_any = any(uc in ['any', 'random'] for uc in user_cats)
            if is_any:
                state['category_ids'] = []
                mdprint("**Category mode:** *random from all*.")
                save_channel_state(kv, channel, state)
                return
            matching = set()
            not_found = []
            for ucat in set(user_cats):
                found = False
                for cat in categories:
                    if ucat == cat or ucat in cat:
                        matching.add(cat)
                        found = True
                        break
                if not found:
                    not_found.append(ucat)
            if matching:
                state['category_ids'] = list(matching)
                display_cats = [c.replace('-', ' ').title() for c in sorted(matching)]
                mdprint(f"**Categories** set to: **{', '.join(display_cats)}**.")
            else:
                mdprint("**No matching categories set.**")
            if not_found:
                nf_disp = [nf.title() for nf in not_found]
                mdprint(f"**Unknown:** {', '.join(nf_disp)}. See `!trivia categories`.")
            save_channel_state(kv, channel, state)
            return
        elif cmd == 'difficulty':
            if not rest or rest.lower() not in ['easy', 'medium', 'hard']:
                mdprint("**Usage:** `!trivia difficulty <easy|medium|hard>`")
                save_channel_state(kv, channel, state)
                return
            state['difficulty'] = rest.lower()
            mdprint(f"**Difficulty** display set to **{rest}**.")
            save_channel_state(kv, channel, state)
            return
        elif cmd == 'threshold':
            try:
                thresh = float(rest)
                if 0.0 <= thresh <= 1.0:
                    state['threshold'] = thresh
                    mdprint(f"**Threshold** (Levenshtein, dumb/smart) set to **{thresh:.2f}**.")
                else:
                    mdprint("Threshold must be **0.0-1.0**.")
            except ValueError:
                mdprint("**Usage:** `!trivia threshold <0.0-1.0>`")
            save_channel_state(kv, channel, state)
            return
        elif cmd in ['', 'start', 'new', 'question']:
            ask_new_question(kv, channel, state, questions_base=questions_base)
            return
        else:
            mdprint("**Trivia commands:** `mode <dumb/smart>`, `rephrase`, `categories`, `category <any|names>`, `difficulty <lvl>`, `threshold <n>`, `` for answer, `dispute`.")
            save_channel_state(kv, channel, state)
