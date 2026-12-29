pattern = r'none'

from datetime import datetime
from typing import Optional
import dateparser

import llm
from pyylmao.kv.backends.sqlite import KvContext

class ReminderTools(llm.Toolbox):
    name = "Reminder Tool"
    regexes = [r'remind']

    def __init__(self):
        self.kv = KvContext('commands.reminders.notes')
        super().__init__()

    def list_reminders(self, nick: Optional[str] = None, channel: Optional[str] = None) -> str:
        """List active reminders, optionally filtered by nickname or source channel."""
        try:
            reminders = self.kv.get('.', default=[]).expect(list)
            filtered = []
            for i, reminder in enumerate(reminders):
                item = dict(reminder)
                item['id'] = i
                filtered.append(item)
            if nick:
                filtered = [r for r in filtered if r.get('nick', '').lower() == nick.lower()]
            if channel:
                filtered = [r for r in filtered if r.get('channel', '').lower() == channel.lower()]
            if not filtered:
                return "No matching reminders found." if reminders else "No reminders found."
            lines = ["Active Reminders:"]
            for reminder in filtered:
                ts = reminder.get('timestamp', 0)
                when = datetime.fromtimestamp(ts).astimezone().strftime('%Y-%m-%d %H:%M:%S %Z %z') if ts else 'unknown time'
                lines.append(f"  - [{reminder['id']}] '{reminder.get('reminder')}' for {reminder.get('nick')} in {reminder.get('channel')} at {when}")
            return '\n'.join(lines)
        except Exception as exc:
            return f"Error listing reminders: {exc}"

    def create_reminder(self, reminder_text: str, reminder_time: str, nick: str, channel: str, user: Optional[str] = "", host: Optional[str] = "") -> str:
        """
        Create a reminder and persist the IRC source target used for delivery.

        Parameters:
        - reminder_text: Reminder text, without the time expression.
        - reminder_time: ISO 8601 timestamp or natural-language future time.
        - nick: Exact nickname of the requesting user.
        - channel: Exact dynamic IRC source target from the current message event (for example #tcl for a channel message, or the nickname for a private message). This is required; never omit, invent, or hardcode it.
        - user: IRC username of the creator, if available.
        - host: IRC hostname of the creator, if available.
        """
        try:
            channel = str(channel or '').strip()
            nick = str(nick or '').strip().lstrip('~')
            if not channel:
                return "Error: The invoking IRC source target is required; reminder was not saved."
            if not nick:
                return "Error: The invoking nickname is required; reminder was not saved."

            now_dt = datetime.now().astimezone()
            normalized = reminder_time.replace('Z', '+00:00')
            try:
                reminder_date = datetime.fromisoformat(normalized)
            except ValueError:
                reminder_date = dateparser.parse(reminder_time, settings={
                    'PREFER_DATES_FROM': 'future',
                    'RELATIVE_BASE': now_dt.replace(tzinfo=None),
                    'TIMEZONE': now_dt.tzname(),
                    'RETURN_AS_TIMEZONE_AWARE': True,
                })
            if reminder_date is None:
                return "Error: Could not parse reminder time."
            if reminder_date.tzinfo is None:
                reminder_date = reminder_date.astimezone()
            timestamp = int(reminder_date.timestamp())
            if timestamp <= int(now_dt.timestamp()):
                return f"Error: The parsed reminder time ({reminder_date.isoformat()}) is in the past."

            entry = {'nick': nick, 'user': user or '', 'host': host or '', 'channel': channel,
                     'reminder': reminder_text, 'timestamp': timestamp}
            if not self.kv.append('.', entry):
                return "Error: Failed to save the reminder."
            when = reminder_date.astimezone().strftime('%Y-%m-%d %H:%M:%S %Z %z')
            return f"Created reminder [{reminder_text}] for {nick} in {channel} at {when}."
        except Exception as exc:
            return f"Error creating reminder: {exc}"

    def delete_reminder(self, reminder_id: int) -> str:
        """Delete an active reminder by its list ID."""
        try:
            reminders = self.kv.get('.', default=[]).expect(list)
            if reminder_id < 0 or reminder_id >= len(reminders):
                return f"Error: Invalid reminder ID {reminder_id}."
            removed = reminders.pop(reminder_id)
            if self.kv.set('.', reminders, allow_type_override=True):
                return f"Successfully deleted reminder [{reminder_id}]: '{removed.get('reminder')}'."
            return "Error: Failed to save changes."
        except Exception as exc:
            return f"Error deleting reminder: {exc}"

    def edit_reminder(self, reminder_id: int, reminder_text: Optional[str] = None,
                      reminder_time: Optional[str] = None, nick: Optional[str] = None,
                      channel: Optional[str] = None, user: Optional[str] = None,
                      host: Optional[str] = None) -> str:
        """Edit an active reminder. A supplied channel must be a nonempty IRC source target."""
        try:
            reminders = self.kv.get('.', default=[]).expect(list)
            if reminder_id < 0 or reminder_id >= len(reminders):
                return f"Error: Invalid reminder ID {reminder_id}."
            reminder = reminders[reminder_id]
            if reminder_text is not None: reminder['reminder'] = reminder_text
            if nick is not None:
                nick = str(nick).strip().lstrip('~')
                if not nick: return "Error: Nickname cannot be empty."
                reminder['nick'] = nick
            if channel is not None:
                channel = str(channel).strip()
                if not channel: return "Error: Channel/source target cannot be empty."
                reminder['channel'] = channel
            if user is not None: reminder['user'] = user
            if host is not None: reminder['host'] = host
            if reminder_time is not None:
                now_dt = datetime.now().astimezone()
                try:
                    parsed = datetime.fromisoformat(reminder_time.replace('Z', '+00:00'))
                except ValueError:
                    parsed = dateparser.parse(reminder_time, settings={'PREFER_DATES_FROM': 'future', 'RELATIVE_BASE': now_dt.replace(tzinfo=None), 'TIMEZONE': now_dt.tzname(), 'RETURN_AS_TIMEZONE_AWARE': True})
                if parsed is None: return "Error: Could not parse new reminder time."
                if parsed.tzinfo is None: parsed = parsed.astimezone()
                if int(parsed.timestamp()) <= int(now_dt.timestamp()): return "Error: New reminder time must be in the future."
                reminder['timestamp'] = int(parsed.timestamp())
            reminders[reminder_id] = reminder
            if self.kv.set('.', reminders, allow_type_override=True):
                return f"Successfully updated reminder [{reminder_id}]."
            return "Error: Failed to save changes."
        except Exception as exc:
            return f"Error editing reminder: {exc}"

@llm.hookimpl
def register_tools(register):
    tools = ReminderTools()
    register(tools.list_reminders, 'list_reminders')
    register(tools.create_reminder, 'create_reminder')
    register(tools.delete_reminder, 'delete_reminder')
    register(tools.edit_reminder, 'edit_reminder')
    register(ReminderTools, 'ReminderTools')
