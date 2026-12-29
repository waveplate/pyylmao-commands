import llm
import asyncio
import io
import threading
from pyylmao.utils import bind_output


class EvalTool(llm.Toolbox):
    name = "Python Eval Tool"
    regexes = [r"eval", r"exec", r"python"]
    pattern = r"^!eval (.+)$"

    def __init__(self, event=None, args=None):
        self.event = event
        self.args = args
        super().__init__()

    def _onload(self):
        # The runner owns the command output sink. Use a capture-only worker so
        # evaluated writes cannot also reach the runner through the inherited
        # stdout/stderr routing. Replay the captured result exactly once.
        result = self.python_eval(self.args[0], silent=True, command=True)
        if result != "(no output)":
            print(result)

    def python_eval(self, code: str, silent: bool = False, command: bool = False) -> str:
        """
        Evaluate Python code and return the output.

        Args:
            code: The Python code to evaluate.
            silent: If True, do not relay output to the active sink.
            command: True when called through the direct IRC command.
        """
        ns = {
            "__name__": "__main__",
            "__builtins__": __builtins__,
        }
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()

        def sink(line, stream):
            target = stdout_buf if stream == "stdout" else stderr_buf
            target.write(line + "\n")

        def execute():
            try:
                compiled = compile(code, "<string>", "exec")
                exec(compiled, ns, ns)

                for name in ("entrypoint", "run"):
                    fn = ns.get(name)
                    if callable(fn):
                        res = fn()
                        if asyncio.iscoroutine(res):
                            asyncio.run(res)
                        break
            except Exception:
                import traceback
                traceback.print_exc()

        def worker():
            with bind_output(sink):
                execute()

        thread = threading.Thread(target=worker)
        thread.start()
        thread.join()

        stdout_out = stdout_buf.getvalue().strip()
        stderr_out = stderr_buf.getvalue().strip()

        result = ""
        if stdout_out:
            result += f"--- STDOUT ---\n{stdout_out}\n"
        if stderr_out:
            result += f"--- STDERR ---\n{stderr_out}\n"
        if not result:
            result = "(no output)"

        return result.strip()


@llm.hookimpl
def register_tools(register):
    tool = EvalTool()
    register(tool.python_eval, "python_eval")
