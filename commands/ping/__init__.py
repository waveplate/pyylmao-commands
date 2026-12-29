import llm

class PingTool(llm.Toolbox):
    class_name = "PingTool"
    pattern = r'^ping$'

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        print("p0ng!")
