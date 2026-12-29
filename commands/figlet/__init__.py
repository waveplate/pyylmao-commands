import llm

class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'^!(?:fg|f.glet) (.+?) (.*)$'

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        args = self.args
        channel = self.event.channel if self.event else ''
        nickname = self.event.nickname if self.event else ''
        username = self.event.username if self.event else ''
        hostname = self.event.hostname if self.event else ''

        import pyfiglet
        import os
        from pyylmao.config import BASE_DIR

        font_name = args[0]
        text = args[1]

        font_path = os.path.join(BASE_DIR, f'assets/figlet/{font_name}')

        assets_dir = os.path.realpath(os.path.join(BASE_DIR, 'assets', 'figlet'))

        try:
            real_font_path = os.path.realpath(font_path)
            if not real_font_path.startswith(assets_dir):
                raise pyfiglet.FontNotFound(f"Font '{font_name}' not found.")
            figlet = pyfiglet.Figlet(font=real_font_path, width=4000)
            result = figlet.renderText(text)
        except pyfiglet.FontNotFound:
            result = f"Error: Font '{font_name}' not found."

        print(result)

