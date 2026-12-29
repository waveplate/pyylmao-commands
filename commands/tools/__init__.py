"""Inspect registered command tools and the configured decision pool."""

import llm
from pyylmao.acl import acl_manager

from ..gpt.common import irc_print
from ..gpt.tool_decisions import get_decision_tools
from ..gpt.tools import get_tools_by_command


class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r"^!tools ?(enabled)?$"

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        groups = get_tools_by_command()
        registry = {
            name: tool for tools in groups.values() for name, tool in tools.items()
        }
        decision_tools = get_decision_tools(registry, groups)
        user = acl_manager.authenticate_irc(
            self.event.nickname, self.event.username, self.event.hostname
        )
        rows = {}
        for command_name, tools in groups.items():
            for tool in tools.values():
                if not isinstance(tool, llm.Tool):
                    continue
                if not acl_manager.is_allowed(user, tool.name, default_allow=True):
                    continue
                candidate = tool.name in decision_tools
                if self.args[0] == "enabled" and not candidate:
                    continue
                rows[tool.name] = (command_name, candidate)

        lines = [
            "| Tool | Command | Decision candidate |",
            "| --- | --- | --- |",
        ]
        for name, (command_name, candidate) in sorted(
            rows.items(), key=lambda item: (not item[1][1], item[0])
        ):
            lines.append(
                f"| {name} | {command_name} | {'Yes' if candidate else 'No'} |"
            )
        irc_print("\n".join(lines), colour="14", markdown=True)
