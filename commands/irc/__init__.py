import time
import llm
from datetime import datetime, timezone
from typing import Optional, Any
from pyylmao.kv.backends.sqlite import KvContext
import textwrap
import pyylmao.adapters.irc
from pyylmao.connector import connection as current_connection

WRAPLEN = 400
USER_MODES = (
    ('q', 'owner', '~'), ('a', 'admin', '&'), ('o', 'op', '@'),
    ('h', 'halfop', '%'), ('v', 'voice', '+'),
)


def _readable_lines(lines: list[str]) -> str:
    return '\n'.join(textwrap.fill(line, width=WRAPLEN, subsequent_indent='  ',
                                   break_long_words=False, break_on_hyphens=False)
                     for line in lines)


def _mode_description(modes) -> str:
    modes = set(modes or ())
    known = {mode for mode, _, _ in USER_MODES}
    labels = [label for mode, label, _ in USER_MODES if mode in modes]
    labels.extend(f'mode +{mode}' for mode in sorted(modes - known))
    return ', '.join(labels)


def _idle_text(seconds) -> str:
    if seconds is None:
        return 'not reported'
    remaining = max(0, int(seconds))
    parts = []
    for unit, suffix in ((86400, 'd'), (3600, 'h'), (60, 'm'), (1, 's')):
        amount, remaining = divmod(remaining, unit)
        if amount:
            parts.append(f'{amount}{suffix}')
    return ' '.join(parts) or '0s'


def _signon_text(timestamp) -> str:
    if timestamp is None:
        return 'not reported'
    return datetime.fromtimestamp(timestamp, timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')

def _formatted_list(text: str, colour: str) -> list[str]:
    out = list()
    if not text:
        return out
    if colour:
        colour = "\x03" + colour
    lines = text.split("\n")
    for line in lines:
        for subline in textwrap.wrap(line, width=WRAPLEN):
            out.append(f"{colour}{subline}")
    return out

def _validate_type(value: Any, expected_type: type) -> str:
    if not isinstance(value, expected_type):
        return f'__UNEXPECTED_TYPE__: {type(value).__name__.upper()}'
    return value

class IrcTools(llm.Toolbox):
    name = "IRC Tool"
    pattern = r"^!irc\s+(.*)$"
    trigger_on = ["pubmsg", "privmsg"]
    match_field = "text"
    regexes = [r'irc', r'channel', r'hostname', r'nick', r'chatter', r'privmsg', r'whois', r'msg', r'user', r'pm']

    def __init__(self, event=None, args=None, colour: str = "", connection=None):
        self.event = event
        self.args = args
        adapter = getattr(event, 'adapter', None)
        self._bot = getattr(adapter, 'bot_instance', None) or pyylmao.adapters.irc.bot
        self._connection = connection or (adapter.get_connection() if adapter else None) or current_connection
        self._colour = str(colour)
        self._kv = KvContext('pyylmao.irc')
        super().__init__()

    def _onload(self):
        raw = ""
        if self.args and len(self.args) > 0 and self.args[0]:
            raw = self.args[0].strip()
        if not raw:
            print("Usage: !irc <CMD> [...]\nE.g. !irc WHOIS nick | !irc PART #channel [:msg] | !irc PRIVMSG #channel :hello | !irc JOIN #c | !irc NICK foo | !irc KICK #c nick :reason | !irc MODE #c +o nick | !irc TOPIC #c :topic | !irc NOTICE nick :hi | !irc INVITE nick #c")
            return
        print(self.irc_command(raw))

    def _format_type_error(self, value: Any, expected_type: type, context: str = "") -> str:
        actual_type = type(value).__name__
        expected_name = expected_type.__name__
        context_msg = f" for {context}" if context else ""
        return f"Error: Expected {expected_name} but got {actual_type}{context_msg}. The data may be corrupted or in an unexpected format."

    # ---- Write methods ----

    def _privmsg(self, target: str, message: str) -> str:
        """
        Send a PRIVMSG to a channel or user

        Returns: PRIVMSG confirmation message, or error message
        """
        try:
            for line in _formatted_list(message, self._colour):
                self._connection.privmsg(target, line)
            return f"Message sent to {target}"
        except Exception as e:
            return f"Error sending message to {target}: {str(e)}"

    def _notice(self, target: str, message: str) -> str:
        """
        Send a NOTICE to a channel or user

        Returns: NOTICE confirmation message, or error message
        """
        try:
            self._connection.notice(target, message)
            return f"Notice sent to {target}"
        except Exception as e:
            return f"Error sending notice to {target}: {str(e)}"

    def _join(self, channel: str, key: Optional[str] = None):
        """
        Join a channel.

        Returns: JOIN confirmation message, or error message
        """
        try:
            self._connection.join(channel, key or "")
            return f"Join request sent for {channel}. Use channel_list() to verify you joined successfully."
        except Exception as e:
            return f"Error joining {channel}: {str(e)}"

    def _part(self, channel: str, message: Optional[str] = None):
        """
        Leave a channel.
        Returns: Success confirmation message, or error message
        """
        try:
            self._connection.part(channel, message or "Leaving")
            return f"Part request sent for {channel}. Use channel_list() to verify you left successfully."
        except Exception as e:
            return f"Error leaving {channel}: {str(e)}"

    def _invite(self, channel: str, nick: str):
        """
        Invite a user to a channel
        Returns: Success confirmation message, or error message
        """
        try:
            self._connection.invite(nick, channel)
            return f"Invitation sent to {nick} for {channel}"
        except Exception as e:
            return f"Error inviting {nick} to {channel}: {str(e)}"

    def _kick(self, channel: str, nick: str, reason: Optional[str] = None):
        """
        Kick a user from a channel
        Returns: Confirmation message, or error message. Use get_channel_users() to verify the kick was successful.
        """
        try:
            self._connection.kick(channel, nick, reason or "Bye")
            return f"Kick request sent for {nick} from {channel}. Use get_channel_users({channel}) to verify the kick was successful."
        except Exception as e:
            return f"Error kicking {nick} from {channel}: {str(e)}"

    def _set_nick(self, new_nick: str):
        """
        Set your nickname to `new_nick`, returns whether the nick change was successful or not.
        Returns: Success confirmation message
        """
        try:
            old_nick = self._connection.get_nickname()
            self._connection.nick(new_nick)
            # Wait for nickname change to take effect (max 3 seconds)

            start_time = time.time()
            while self._connection.get_nickname() == old_nick and time.time() - start_time < 3:
                time.sleep(0.1)

            current_nick = self._connection.get_nickname()
            if current_nick == new_nick:
                return f"Successfully changed nickname from '{old_nick}' to '{new_nick}'"
            elif current_nick != old_nick:
                return f"Nickname changed from '{old_nick}' to '{current_nick}' (server may have modified the requested nickname '{new_nick}')"
            else:
                return f"Nick change to '{new_nick}' sent to server but change not confirmed within timeout. Current nick is still '{current_nick}'"
        except Exception as e:
            return f"Error changing nick to '{new_nick}': {str(e)}"

    def _set_topic(self, channel: str, topic: str):
        """
        Set a new topic for a channel.

        Returns: Success confirmation message. Use get_topic() to verify the change was successful.
        """
        try:
            old_topic = self._kv.get(f'channels.{channel}.topic', default='').expect()
            self._connection.topic(channel, topic)

            # Wait for topic change to take effect (max 3 seconds)
            start_time = time.time()
            while time.time() - start_time < 3:
                current_topic = self._kv.get(f'channels.{channel}.topic', default='').expect()
                if current_topic != old_topic:
                    if current_topic == topic:
                        return f"Successfully changed topic for {channel} to: {topic}"
                    else:
                        return f"Topic for {channel} changed from '{old_topic}' to '{current_topic}' (server may have modified the requested topic)"
                time.sleep(0.1)

            # Timeout reached
            current_topic = self._kv.get(f'channels.{channel}.topic', default='').expect()
            return f"Topic change to '{topic}' sent for {channel} but change not confirmed within timeout. Current topic is still: {current_topic}"
        except Exception as e:
            return f"Error setting topic for {channel}: {str(e)}"

    def _set_mode(self, target: str, command: str):
        """
        Sets the mode on `target` using the specified `command`.
        """
        try:
            self._connection.mode(target, command)
            return f"Sent: MODE {target} {command}"
        except Exception as e:
            return f"Error setting mode: {str(e)}"

    def irc_command(self, command: str) -> str:
        """Run a supported IRC command on the bot's active connection.

        Accepts PRIVMSG, NOTICE, JOIN, PART, INVITE, KICK, NICK, TOPIC, MODE,
        and WHOIS. For messages, pass a target and trailing text, such as
        "PRIVMSG #channel :Hello". Sends and channel changes take effect live.
        """
        parts = command.strip().split()
        if not parts:
            return "Error: Empty command"
        
        cmd = parts[0].upper()

        if cmd == 'WHOIS':
            if len(parts) != 2:
                return 'Error: WHOIS requires one nickname'
            return self.whois(parts[1])
        
        if cmd == "PRIVMSG":
            if len(parts) < 3:
                return "Error: PRIVMSG requires target and message, e.g.,: PRIVMSG #channel :Hello"
            target = parts[1]
            message = ' '.join(parts[2:])
            if message.startswith(':'):
                message = message[1:]
            return self._privmsg(target, message)
        
        elif cmd == "NOTICE":
            if len(parts) < 3:
                return "Error: NOTICE requires target and message, e.g.,: NOTICE nick :Hello"
            target = parts[1]
            message = ' '.join(parts[2:])
            if message.startswith(':'):
                message = message[1:]
            return self._notice(target, message)
        
        elif cmd == "JOIN":
            if len(parts) < 2:
                return "Error: JOIN requires channel, e.g.,: JOIN #channel [key]"
            channel = parts[1]
            key = parts[2] if len(parts) > 2 else None
            return self._join(channel, key)
        
        elif cmd == "PART":
            if len(parts) < 2:
                return "Error: PART requires channel, e.g.,: PART #channel :Goodbye"
            channel = parts[1]
            message = ' '.join(parts[2:]) if len(parts) > 2 else None
            if message and message.startswith(':'):
                message = message[1:]
            return self._part(channel, message)
        
        elif cmd == "INVITE":
            if len(parts) < 3:
                return "Error: INVITE requires nick and channel, e.g,.: INVITE nick #channel"
            nick = parts[1]
            channel = parts[2]
            return self._invite(channel, nick)
        
        elif cmd == "KICK":
            if len(parts) < 3:
                return "Error: KICK requires channel and nick, e.g.: KICK #channel nick :Reason"
            channel = parts[1]
            nick = parts[2]
            reason = ' '.join(parts[3:]) if len(parts) > 3 else None
            if reason and reason.startswith(':'):
                reason = reason[1:]
            return self._kick(channel, nick, reason)
        
        elif cmd == "NICK":
            if len(parts) < 2:
                return "Error: NICK requires new nickname, e.g.: NICK newnick"
            new_nick = parts[1]
            return self._set_nick(new_nick)
        
        elif cmd == "TOPIC":
            if len(parts) < 3:
                return "Error: TOPIC requires channel and topic, e.g.: TOPIC #channel :New topic"
            channel = parts[1]
            topic = ' '.join(parts[2:])
            if topic.startswith(':'):
                topic = topic[1:]
            return self._set_topic(channel, topic)
        
        elif cmd == "MODE":
            if len(parts) < 3:
                return "Error: MODE requires target and command, e.g.: MODE #channel +o nick"
            target = parts[1]
            mode_cmd = ' '.join(parts[2:])
            return self._set_mode(target, mode_cmd)
        
        else:
            return f"Error: Unknown command '{cmd}'"


    def whois(self, nickname: str) -> str:
        """Query one nickname on the active IRC server for account, status, and channels."""
        try:
            result = self._connection.whois(nickname)
            if result is None:
                return f'No such IRC nickname: {nickname}'
            nick = result.nickname or nickname
            identity = '@'.join(part for part in (result.username, result.hostname) if part)
            heading = f'{nick} ({identity})' if identity else nick
            if result.realname:
                heading += f' — {result.realname}'
            server = result.server or 'not reported'
            if result.server_info:
                server += f' ({result.server_info})'
            channels = []
            for item in result.channels or []:
                roles = _mode_description(item.modes)
                channels.append(f'{item.channel} ({roles})' if roles else item.channel)
            status = f'away — {result.away}' if result.away else 'available'
            return _readable_lines([
                heading,
                f'Server: {server} | Account: {result.account or "none reported"}',
                f'Channels: {", ".join(channels) or "none reported"}',
                f'Idle: {_idle_text(result.idle)} | Signed on: {_signon_text(result.signon)}',
                f'Status: {status} | IRC operator: {"yes" if result.operator else "no"}'
                f' | TLS: {"yes" if result.secure else "not reported"}',
            ])
        except TimeoutError:
            return f'WHOIS query timed out for {nickname}'
        except Exception as error:
            return f'Error querying WHOIS: {error}'

    # ---- Read-only state methods ----

    def channel_list(self) -> str:
        """List channels the bot has joined on its active connection."""
        channels = self._kv.get('channels', default=dict()).expect()
        if not isinstance(channels, dict):
            return self._format_type_error(channels, dict, "channels data")
        if not channels:
            return 'Not joined to any channels.'
        return _readable_lines([f'Channels ({len(channels)}): {", ".join(channels)}'])
    
    def get_channel_users(self, channel: str) -> str:
        """List nicknames from the bot's tracked channel state with IRC mode prefixes."""
        users = self._kv.get(f'channels.{channel}.users', default=dict()).expect()
        if not isinstance(users, dict):
            return self._format_type_error(users, dict, f"users data for {channel}")

        if not users:
            return f'No users recorded for {channel}.'
        names = []
        for nickname, state in users.items():
            prefix = ''
            if isinstance(state, dict):
                modes = set(state.get('modes') or ())
                prefix = ''.join(symbol for mode, _, symbol in USER_MODES if mode in modes)
                prefix = prefix or state.get('prefix') or ''
            names.append(f'{prefix}{nickname}')
        return _readable_lines([f'Users in {channel} ({len(users)}): {", ".join(names)}'])

@llm.hookimpl
def register_tools(register):
    irctools = IrcTools()
    # register(irctools.privmsg, "privmsg")
    # register(irctools.notice, "notice")
    # register(irctools.join, "join")
    # register(irctools.part, "part")
    # register(irctools.invite, "invite")
    # register(irctools.kick, "kick")
    # register(irctools.get_nick, "get_nick")
    # register(irctools.set_nick, "set_nick")
    # register(irctools.set_topic, "set_topic")
    # register(irctools.get_topic, "get_topic")
    # register(irctools.set_mode, "set_mode")
    register(irctools.irc_command, "irc_command")
    register(irctools.channel_list, "channel_list")
    register(irctools.get_channel_users, "get_channel_users")
    register(irctools.whois, "irc_whois")
    register(IrcTools, "IrcTools")
