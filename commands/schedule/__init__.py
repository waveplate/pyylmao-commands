import logging
from typing import List, Optional, Dict
from pyylmao.kv.backends.sqlite import KvContext
from pyylmao.scheduler import get_scheduler, tasks_kv
import llm

logger = logging.getLogger(__name__)

class ScheduleTools(llm.Toolbox):
    name = "Task Scheduler Tool"
    pattern = r"^!schedule(?:\s+(.*))?$"
    trigger_on = 'pubmsg'
    match_field = 'text'
    regexes = [r'schedule', r'timer', r'task']

    def __init__(self, event=None, args=None):
        super().__init__()
        self.event = event
        self.args = args

    def _onload(self):
        args = self.args
        cmd_text = args[0].strip() if args and args[0] else ""

        scheduler = get_scheduler()

        # Parse verbose flags (-v or --verbose) and strip them from cmd_text
        words = cmd_text.split()
        verbose = False
        cleaned_words = []
        for word in words:
            if word.lower() in ("-v", "--verbose"):
                verbose = True
            else:
                cleaned_words.append(word)
        words = cleaned_words

        subcmd = words[0].lower() if words else ""

        if subcmd == "show":
            if len(words) < 2:
                subcmd = "list"
            else:
                task_id = words[1]
                task_res = tasks_kv.get(f"tasks.{task_id}")
                if not task_res.success or not task_res.expect():
                    print(f"\x0304Task '{task_id}' not found.\x0f")
                    return
                task = task_res.expect()
                print(f"\x02Task Details for '{task_id}':\x02")
                print(f"  Enabled: {task.get('enabled', True)}")
                print(f"  Interval: {task.get('interval')} {task.get('unit')}")
                if task.get('at_time'):
                    print(f"  At Time: {task.get('at_time')}")
                if task.get('day_of_week'):
                    print(f"  Day of Week: {task.get('day_of_week')}")
                if task.get('target_channel'):
                    print(f"  Target Channel: {task.get('target_channel')}")
                if task.get('command_name'):
                    print(f"  Command: {task.get('command_name')} {' '.join(task.get('args', []))}")
                print("  \x1dPython Script:\x1d")
                for line in task.get('eval_script', '').strip().split("\n"):
                    print(f"    {line}")
                return

        if not subcmd or subcmd == "list":
            # List tasks
            jobs = scheduler.jobs
            if not jobs:
                print("\x02No scheduled tasks found.\x02")
                return

            print("\x02Scheduled Tasks:\x02")
            for job in jobs:
                task_id = job.job_id
                task_res = tasks_kv.get(f"tasks.{task_id}")
                task_desc = ""
                eval_script = ""
                if task_res.success and task_res.expect():
                    task = task_res.expect()
                    target_channel = task.get("target_channel")
                    chan_info = f" (target: {target_channel})" if target_channel else ""
                    
                    enabled = task.get("enabled", True)
                    status_str = "Active" if enabled else "Disabled"
                    
                    command_name = task.get("command_name")
                    task_args = task.get("args", [])
                    eval_script = task.get("eval_script", "")

                    if command_name:
                        cmd_args = " ".join(task_args)
                        if not verbose and (len(cmd_args) > 60 or "\n" in cmd_args):
                            cmd_args = cmd_args.split("\n")[0][:60] + "..."
                        task_desc = f" | {status_str} | command: {command_name} {cmd_args}{chan_info}"
                    else:
                        task_desc = f" | {status_str} | script only{chan_info}"
                
                next_run_str = job.next_run.strftime("%Y-%m-%d %H:%M:%S") if job.next_run else "never"
                print(f"  - \x02{task_id}\x02: {job} (Next run: {next_run_str}){task_desc}")
                if verbose and eval_script:
                    print("    \x1dPython Script:\x1d")
                    for line in eval_script.strip().split("\n"):
                        print(f"      {line}")
            return

        if subcmd == "disable":
            if len(words) < 2:
                print("\x0304Usage: !schedule disable <task_id>\x0f")
                return
            task_id = words[1]
            print(self.disable_scheduled_task(task_id))
            return

        else:
            print("\x0304Usage: !schedule [list [-v]|show <task_id>|disable <task_id>]\x0f")

    def add_scheduled_task(
        self,
        task_id: str,
        interval: int,
        unit: str,
        eval_script: str,
        command_name: Optional[str] = None,
        args: Optional[List[str]] = None,
        at_time: Optional[str] = None,
        day_of_week: Optional[str] = None,
        timezone: str = "America/Los_Angeles",
        active_window: Optional[Dict[str, int]] = None,
        target_channel: Optional[str] = None,
        enabled: bool = True
    ) -> str:
        """
        Schedule a periodic task that runs a python evaluation script, optionally running a bot command first.
        Can also be used to modify/overwrite an existing task by specifying the same task_id.
        """
        try:
            try:
                compile(eval_script, f"<eval_script_{task_id}>", "exec")
            except Exception as e:
                return f"Failed to schedule task: Python evaluation script has syntax errors: {e}"

            from pyylmao.scheduler import run_task
            
            scheduler = get_scheduler()
            existing = scheduler._get_job_by_id(task_id)
            if existing:
                existing.delete()

            job_builder = scheduler.every(int(interval))
            unit_attr = getattr(job_builder, unit)
            configured = unit_attr() if callable(unit_attr) else unit_attr

            if day_of_week and unit == "weeks":
                day_attr = getattr(configured, day_of_week.lower(), None)
                if day_attr:
                    configured = day_attr() if callable(day_attr) else day_attr

            if at_time:
                configured = configured.at(at_time, tz=timezone)

            job = configured.do(run_task, task_id, id=task_id)

            payload = {
                "task_id": task_id,
                "interval": interval,
                "unit": unit,
                "at_time": at_time,
                "day_of_week": day_of_week,
                "timezone": timezone,
                "active_window": active_window,
                "command_name": command_name,
                "args": args or [],
                "eval_script": eval_script,
                "target_channel": target_channel,
                "enabled": enabled
            }
            tasks_kv.set(f"tasks.{task_id}", payload)

            msg = f"Task '{task_id}' successfully scheduled: run {job}. Next run: {job.next_run}."
            logger.info(f"[ScheduleTools] {msg}")
            return msg

        except Exception as e:
            logger.error(f"[ScheduleTools] Failed to schedule task: {e}", exc_info=True)
            return f"Failed to schedule task: {str(e)}"

    def list_scheduled_tasks(self) -> str:
        """List all currently active scheduled tasks."""
        try:
            scheduler = get_scheduler()
            jobs = scheduler.jobs
            if not jobs:
                return "No scheduled tasks found."

            lines = ["Scheduled Tasks:"]
            for job in jobs:
                task_id = job.job_id
                task_res = tasks_kv.get(f"tasks.{task_id}")
                task_desc = ""
                if task_res.success and task_res.expect():
                    task = task_res.expect()
                    chan_info = f" (target: {task.get('target_channel')})" if task.get("target_channel") else ""
                    cmd_name = task.get('command_name')
                    if cmd_name:
                        task_desc = f" | command: {cmd_name} {' '.join(task.get('args', []))}{chan_info}"
                    else:
                        task_desc = f" | script only{chan_info}"
                
                next_run_str = job.next_run.strftime("%Y-%m-%d %H:%M:%S") if job.next_run else "never"
                lines.append(f"  - {task_id}: {job} (Next run: {next_run_str}){task_desc}")
            return "\n".join(lines)
        except Exception as e:
            return f"Error listing tasks: {str(e)}"

    def delete_scheduled_task(self, task_id: str) -> str:
        """Delete/unschedule a task by its task_id."""
        try:
            scheduler = get_scheduler()
            job = scheduler._get_job_by_id(task_id)
            if not job:
                return f"No task found with ID '{task_id}'"

            job.delete()
            tasks_kv.delete(f"tasks.{task_id}")
            return f"Task '{task_id}' successfully deleted."
        except Exception as e:
            return f"Error deleting task: {str(e)}"

    def test_evaluation_script(
        self,
        eval_script: str,
        command_name: Optional[str] = None,
        args: Optional[List[str]] = None,
        target_channel: Optional[str] = None
    ) -> str:
        """Dry-run/test an evaluation script against live output from a command."""
        import json
        import traceback

        try:
            try:
                compile(eval_script, "<test_eval_script>", "exec")
            except Exception as e:
                return json.dumps({
                    "success": False,
                    "error": f"Syntax error in eval_script: {e}",
                    "command_output": "",
                    "actions": []
                }, indent=4)

            output = ""
            if command_name:
                from pyylmao.scheduler import run_command_locally
                from pyylmao.adapters.irc import bot as irc_bot
                from pyylmao.adapters.base import MessageEvent

                mock_event = MessageEvent(
                    event_type="pubmsg",
                    text="",
                    channel=target_channel or "#test",
                    nickname="tester",
                    username="tester",
                    hostname="localhost",
                    adapter=irc_bot.adapter if irc_bot else None
                )

                try:
                    output = run_command_locally(command_name, args or [], mock_event)
                except Exception as e:
                    return json.dumps({
                        "success": False,
                        "error": f"Failed to run command '{command_name}': {e}",
                        "command_output": "",
                        "actions": []
                    }, indent=4)

            actions = []
            channels = irc_bot.adapter.get_channels() if irc_bot else ["#test"]

            def send_message(channel: str, message: str):
                actions.append({"action": "send_message", "channel": channel, "message": message})

            def send_reply(message: str):
                actions.append({"action": "send_reply", "channel": target_channel or "#test", "message": message})

            def send_to_all_channels(message: str):
                actions.append({"action": "send_to_all_channels", "message": message})

            def delete_self():
                actions.append({"action": "delete_self"})

            def disable_self():
                actions.append({"action": "disable_self"})

            def schedule_next(interval: int, unit: Optional[str] = None):
                actions.append({"action": "schedule_next", "interval": interval, "unit": unit})

            eval_globals = {
                "output": output,
                "channels": channels,
                "target_channel": target_channel,
                "send_message": send_message,
                "send_reply": send_reply,
                "send_to_all_channels": send_to_all_channels,
                "delete_self": delete_self,
                "disable_self": disable_self,
                "schedule_next": schedule_next,
                "__builtins__": __builtins__
            }

            try:
                exec(eval_script, eval_globals, eval_globals)
                return json.dumps({
                    "success": True,
                    "error": None,
                    "command_output": output,
                    "actions": actions
                }, indent=4)
            except Exception as e:
                return json.dumps({
                    "success": False,
                    "error": f"Runtime error in evaluation script: {e}\n{traceback.format_exc()}",
                    "command_output": output,
                    "actions": actions
                }, indent=4)

        except Exception as e:
            return json.dumps({
                "success": False,
                "error": f"Unexpected error during test: {e}",
                "command_output": "",
                "actions": []
            }, indent=4)

    def read_scheduled_task(self, task_id: str) -> str:
        """Read the full details, configuration, and Python script of an existing scheduled task."""
        try:
            task_res = tasks_kv.get(f"tasks.{task_id}")
            if not task_res.success:
                return f"Task '{task_id}' not found."
            task = task_res.expect(dict)
            import json
            return json.dumps(task, indent=4)
        except Exception as e:
            return f"Error reading task '{task_id}': {e}"

    def disable_scheduled_task(self, task_id: str) -> str:
        """Disable an existing scheduled task, pausing its execution without deleting it."""
        try:
            task_res = tasks_kv.get(f"tasks.{task_id}")
            if not task_res.success:
                return f"Task '{task_id}' not found."
            task = task_res.expect(dict)
            task["enabled"] = False
            tasks_kv.set(f"tasks.{task_id}", task)
            return f"Task '{task_id}' has been disabled successfully."
        except Exception as e:
            return f"Error disabling task '{task_id}': {e}"

    def enable_scheduled_task(self, task_id: str) -> str:
        """Enable a disabled scheduled task, resuming its execution."""
        try:
            task_res = tasks_kv.get(f"tasks.{task_id}")
            if not task_res.success:
                return f"Task '{task_id}' not found."
            task = task_res.expect(dict)
            task["enabled"] = True
            tasks_kv.set(f"tasks.{task_id}", task)
            return f"Task '{task_id}' has been enabled successfully."
        except Exception as e:
            return f"Error enabling task '{task_id}': {e}"

    def trigger_scheduled_task(self, task_id: str, dry_run: bool = False) -> str:
        """Trigger a scheduled task immediately for debugging and testing."""
        try:
            from pyylmao.scheduler import trigger_task_sync
            import json
            res = trigger_task_sync(task_id, dry_run=dry_run)
            return json.dumps(res, indent=4)
        except Exception as e:
            return f"Error triggering task '{task_id}': {e}"

@llm.hookimpl
def register_tools(register):
    tools = ScheduleTools()
    register(tools.add_scheduled_task, "add_scheduled_task")
    register(tools.list_scheduled_tasks, "list_scheduled_tasks")
    register(tools.delete_scheduled_task, "delete_scheduled_task")
    register(tools.test_evaluation_script, "test_evaluation_script")
    register(tools.read_scheduled_task, "read_scheduled_task")
    register(tools.disable_scheduled_task, "disable_scheduled_task")
    register(tools.enable_scheduled_task, "enable_scheduled_task")
    register(tools.trigger_scheduled_task, "trigger_scheduled_task")
    register(ScheduleTools, "ScheduleTools")
