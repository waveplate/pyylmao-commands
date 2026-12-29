import llm

import time
from pyylmao.kv.backends.sqlite import KvContext

class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'!todo\s*(.*)'

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        args = self.args
        channel = self.event.channel if self.event else ''
        nickname = self.event.nickname if self.event else ''
        username = self.event.username if self.event else ''
        hostname = self.event.hostname if self.event else ''

        rest = args[0] if args else ''
        lists_key = 'commands.todo.lists'
        kv = KvContext()
    
        def find_own(userdicts, nick, user, host):
            for ud in userdicts:
                if ud.get('_nick') == nick:
                    return ud
            for ud in userdicts:
                if ud.get('_user') == user and ud.get('_host') == host:
                    ud['_nick'] = nick
                    return ud
            return None
    
        def find_by_nick(userdicts, target_nick):
            for ud in userdicts:
                if ud.get('_nick') == target_nick:
                    return ud
            return None
    
        def print_todos(user_nick, todos):
            if not todos:
                print(f"{user_nick}: No todos.")
                return
            print(f"\x0310\x1F\x02{user_nick}'s Todos\x02\x1F\x03")
            for i, t in enumerate(todos, 1):
                num = f"\x0308\x02{i}.\x02\x03"
                if t['done']:
                    symbol = "✓"
                    text_color = "\x0314"  # grey
                    print(f"{num} {symbol} {text_color}{t['todo']}\x03")
                else:
                    symbol = "●"
                    text_color = "\x0300"  # white
                    print(f"{num} {symbol} {text_color}{t['todo']}\x03")
    
        split_args = rest.strip().split(maxsplit=1)
        subcmd = split_args[0].lower() if split_args else ''
    
        if not subcmd:
            # List own
            userdicts = kv.get(lists_key, default=[]).expect(list)
            ud = find_own(userdicts, nickname, username, hostname)
            todos = ud['todos'] if ud else []
            print_todos(nickname, todos)
            return
    
        if subcmd == 'list':
            userdicts = kv.get(lists_key, default=[]).expect(list)
            if len(split_args) > 1:
                other_nick = split_args[1].strip()
                ud = find_by_nick(userdicts, other_nick)
                todos = ud['todos'] if ud else []
                print_todos(other_nick, todos)
            else:
                # List active summary
                had_active = False
                for ud in userdicts:
                    todos = ud.get('todos', [])
                    not_done = [t for t in todos if not t.get('done', False)]
                    if not not_done:
                        continue
                    had_active = True
                    print_todos(ud['_nick'], todos)
                if not had_active:
                    print("\x0310No active todos for any user.\x03")
            return
    
        # own modify ops
        userdicts = kv.get(lists_key, default=[]).expect(list)
        ud = find_own(userdicts, nickname, username, hostname)
        todos = ud['todos'] if ud else []
    
        if subcmd == 'del':
            if len(split_args) <= 1:
                print(f"{nickname}: Usage: !todo del <index>")
                return
            try:
                index = int(split_args[1]) - 1
                if ud is None or not 0 <= index < len(todos):
                    print(f"{nickname}: Invalid index.")
                    return
                todo_txt = todos[index]['todo']
                del todos[index]
                kv.set(lists_key, userdicts)
                print(f"{nickname}: Deleted todo {split_args[1]} - '{todo_txt}'")
            except ValueError:
                print(f"{nickname}: Invalid number for del.")
            return
    
        if subcmd == 'done':
            if len(split_args) <= 1:
                print(f"{nickname}: Usage: !todo done <num>")
                return
            try:
                index = int(split_args[1]) - 1
                if ud is None or not 0 <= index < len(todos):
                    print(f"{nickname}: Invalid index.")
                    return
                todos[index]['done'] = True
                todos[index]['completed'] = time.time()
                kv.set(lists_key, userdicts)
                print(f"{nickname}: Marked todo {split_args[1]} as done.")
            except ValueError:
                print(f"{nickname}: Invalid number for done.")
            return
    
        # add new todo
        todo_text = rest.strip()
        if not todo_text:
            print(f"{nickname}: Usage: !todo <text> to add.")
            return
    
        userdicts = kv.get(lists_key, default=[]).expect(list)
        ud = find_own(userdicts, nickname, username, hostname)
        if ud is None:
            ud = {
                '_nick': nickname,
                '_user': username,
                '_host': hostname,
                'todos': []
            }
            userdicts.append(ud)
        new_item = {
            "todo": todo_text,
            "done": False,
            "created": time.time(),
            "completed": -1
        }
        ud['todos'].append(new_item)
        kv.set(lists_key, userdicts)
        print_todos(nickname, ud['todos'])

