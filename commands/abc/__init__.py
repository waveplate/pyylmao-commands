import llm


class AbcCommand(llm.Toolbox):
    name = "ABC Command"
    pattern = r'^!abc (.+)$'

    def __init__(self, event=None, args=None):
        self.event = event
        self.args = args

    def _onload(self):
        if not self.args:
            return

        separator = '\u200c' * 4
        output = []
        previous_was_letter = False

        for char in self.args[0].lower():
            if 'a' <= char <= 'z':
                if previous_was_letter:
                    output.append(separator)
                output.append(chr(0x1F1E6 + ord(char) - ord('a')))
                previous_was_letter = True
            elif char == ' ':
                output.append('  ')
                previous_was_letter = False

        if output:
            print(''.join(output))
