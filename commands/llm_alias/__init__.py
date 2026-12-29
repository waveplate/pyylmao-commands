
import json
import os
import llm

from pathlib import Path
from typing import Dict, Optional, Tuple

def _load_aliases() -> Dict[str, str]:
    """
    Loads aliases directly from the file for read-only operations, as the
    llm library does not provide a function for listing all aliases.
    """
    llm_user_path = Path(os.environ.get("LLM_USER_PATH", Path.home() / ".llm"))
    path = llm_user_path / "aliases.json"
    
    if not path.exists():
        print(f"Aliases file not found at {path}. Returning empty aliases.")
        return {}
    try:
        with path.open("r") as f:
            return json.load(f)
    except (json.JSONDecodeError, FileNotFoundError):
        print(f"Failed to load aliases from {path}. Returning empty aliases.")
        return {}

class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'^!alias ([a-z\-]+) ?([^ ]*) ?([^ ]*?)?$'

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        args = self.args
        channel = self.event.channel if self.event else ''
        nickname = self.event.nickname if self.event else ''
        username = self.event.username if self.event else ''
        hostname = self.event.hostname if self.event else ''


        command = args[0]

        if command == 'list':
        
            aliases = _load_aliases()
            if not aliases:
                print("No aliases are set.")
        
            for alias, model in aliases.items():
                print(f"'{alias}' -> '{model}'")

        elif command == 'get':
            if len(args) < 2:
                print("Usage: !alias get <alias_name>")
            alias = args[1]
            model = _load_aliases().get(alias)
            print(f"'{alias}' -> '{model}'") if model else f"Alias '{alias}' not found."

        elif command == 'set':
            if len(args) < 3:
                print("Usage: !alias set <alias_name> <model_id>")
            alias, model_id = args[1], ' '.join(args[2:])
            llm.set_alias(alias, model_id)
            print(f"Alias '{alias}' set to '{model_id}'.")

        elif command == 'delete':
            if len(args) < 2:
                print("Usage: !alias delete <alias_name>")
            alias = args[1]
            try:
                llm.remove_alias(alias)
                print(f"Alias '{alias}' removed.")
            except KeyError as e:
                return str(e)

        elif command == 'set-default':
            if len(args) < 2:
                print("Usage: !alias default <model_id_or_alias>")
            model_id = args[1]
            llm.set_default_model(model_id)
            print(f"Default model set to '{model_id}'.")

        elif command == 'get-default':
            if llm.get_default_model(default=None) is None:
                print("No default model has been set.")
            model = llm.get_default_model()
            print(f"The current default model is: {model}")

        else:
            print(f"Unknown command: '{command}'. Use list, get, set, delete, set-default, or get-default.")
            # print usage for all commands
            print("Usage: !alias <command> [args]")
            print("Commands:")
            print("  list - List all aliases")
            print("  get <alias> - Get the model for an alias")
            print("  set <alias> <model_id> - Set an alias for a model")
            print("  delete <alias_name> - Delete an alias")
            print("  set-default <model_id_or_alias> - Set the default model")
            print("  get-default - Get the current default model")
            print("Example: !alias set myalias gpt-4")
            print("Example: !alias get myalias")

