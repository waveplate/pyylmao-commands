"""IRC command entry point for GPT conversations."""

import llm

from .common import _CMD_RE
from .invocation import run_command


class Command(llm.Toolbox):
    class_name = "Command"
    pattern = _CMD_RE.pattern
    trigger_on = ["privmsg", "pubmsg"]

    def __init__(self, event, args):
        self.event = event
        self.args = args

    async def _onload(self):
        await run_command(self.event, self.args)
