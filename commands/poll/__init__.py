import llm

import re
from pyylmao.helpers import md2irc
from pyylmao.kv.backends.sqlite import KvContext

def sanitize_key(part):
    return re.sub(r'[^a-zA-Z0-9._@-]', '_', part)

class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'^(!poll(?:\s+.*)?|\?poll|[a-zA-Z])$'

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        args = self.args
        channel = self.event.channel if self.event else ''
        nickname = self.event.nickname if self.event else ''
        username = self.event.username if self.event else ''
        hostname = self.event.hostname if self.event else ''

        if not args or not args[0]:
            return

        full_cmd = args[0].strip()
    
        kv = KvContext('commands.poll')
        channel_key = f"state.{sanitize_key(channel)}"
    
        if full_cmd.lower() == "?poll":
            data = kv.get(channel_key, default=None).expect()
            if not data:
                print(f"{nickname}: No active poll in this channel.")
                return

            question = data.get('question', 'What is your choice?')
            options = data.get('options', {})
            votes = data.get('votes', {})
            labels = data.get('labels', sorted(options.keys()))

            vote_counts = {k: len(votes.get(k, [])) for k in options}
            total_votes = sum(vote_counts.values())
            max_votes = max(vote_counts.values()) if vote_counts else 0

            out = f"**{question}** 📊\n"
            for k in labels:
                count = vote_counts.get(k, 0)
                lead = " 👑" if count == max_votes and max_votes > 0 else ""
                out += f"**{k}**: **{options.get(k, '')}**{lead} ({count})\n"

            out += f"Total votes: {total_votes}\n"

            mdout = md2irc(out)
            print(mdout.decode('utf-8'))
            return

        if len(full_cmd) == 1 and full_cmd.upper() in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            vote = full_cmd.upper()
            data = kv.get(channel_key, default=None).expect()
            if not data:
                return # Ignore silently, not a poll command
        
            options = data.get('options', {})
            if vote not in options:
                return # Ignore silently
        
            voters = data.get('voters', [])
            user_id = f"{nickname}@{hostname}"
            if user_id in voters:
                print(f"{nickname}: You have already voted!")
                return
            
            votes = data.get('votes', {})
            if vote not in votes:
                votes[vote] = []
            votes[vote].append(user_id)
            voters.append(user_id)
        
            data['votes'] = votes
            data['voters'] = voters
            kv.set(channel_key, data)
            md2irc(f"🗳️ {nickname} voted for **{vote}**!", output_fn=print)
            return

        if full_cmd.lower().startswith("!poll"):
            arg = full_cmd[5:].strip()
        
            if arg and arg.upper() == "STOP":
                data = kv.get(channel_key, default=None).expect()
                if data:
                    kv.delete(channel_key)
                    print(f"🛑 Poll stopped by {nickname}!")
                else:
                    print(f"{nickname}: No active poll to stop.")
                return

            if not arg:
                print(
                    f'{nickname}: No options provided. Format: !poll ' 
                    '"What to eat? A. Buttersnaps B. Peaches C. Salmak" etc'
                )
                return

            # Parse question and options - now specifically expecting A-Z prefixes
            options_match = re.search(r'\b([A-Za-z])\.\s*', arg, re.IGNORECASE)
            if not options_match:
                print(
                    f'{nickname}: No valid options found. Need letter followed by dot. ' 
                    'Example: !poll Favorite food? A. Buttersnaps B. Peaches C. Salmak'
                )
                return

            pos = options_match.start()
            question = arg[:pos].rstrip()

            if not question:
                question = 'Poll?'

            if not re.search(r'[.!?]$', question):
                question += '?'

            options_text = arg[pos:].lstrip()
            options_raw = re.findall(
                r'([A-Za-z])\.\s*(.*?)(?=\s*[A-Za-z]\.|$)',
                options_text,
                re.IGNORECASE | re.DOTALL
            )

            options = {}
            labels = []

            for label_raw, opt in options_raw:
                label = label_raw.strip().upper()
                opt_clean = opt.strip().rstrip(' .,?!;')
                if label not in options and opt_clean:
                    options[label] = opt_clean
                    labels.append(label)

            if len(options) < 2:
                print(
                    f'{nickname}: Need at least 2 options. Example: !poll ' 
                    '"What to eat? A. Pizza B. Tacos"'
                )
                return

            poll_data = {
                'question': question,
                'options': options,
                'labels': labels,
                'votes': {k: [] for k in options},
                'voters': []
            }

            try:
                kv.set(channel_key, poll_data)

                out = f"🗳️ **New Poll: {question}** started by {nickname}:\n"
                for k in labels:
                    out += f"  **{k}**: **{options[k]}**\n"

                vote_labels_str = ", ".join([f"**{k}**" for k in labels])
                out += (
                    f"Reply with just {vote_labels_str} to vote "
                    "(one per person)! 🗳️\n"
                )

                mdout = md2irc(out)
                print(mdout.decode('utf-8').strip())

            except Exception as e:
                print(f"{nickname}: Error saving poll: {str(e)}")

