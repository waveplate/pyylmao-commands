import os
import re
import requests
import sys
import llm
from typing import Optional, List, Dict, Any, Union
from pyylmao.kv.backends.sqlite import KvContext

class NtfyTools(llm.Toolbox):
    name = "Ntfy Tool"
    class_name = "NtfyTools"
    pattern = r'^!notify\s+(\S+)\s+(.+)$'
    trigger_on = 'pubmsg'
    match_field = 'text'
    regexes = [r'notif', r'alert', r'inform', r'let \w+ know']

    def __init__(self, event=None, args=None):
        super().__init__()
        self.event = event
        self.args = args
        self.kv = KvContext('commands.ntfy')

    def _onload(self):
        if not self.args or len(self.args) < 2:
            print("Usage: !notify <topic> <message>")
            sys.exit(0)

        topic = (self.args[0] or '').strip()
        message = (self.args[1] or '').strip()

        if not topic or not message:
            print("Usage: !notify <topic> <message>")
            sys.exit(0)

        try:
            result = self.send_notification(topic=topic, message=message)
        except Exception as e:
            print(f"Failed to send notification: {e}")
            sys.exit(1)

        if result.startswith("Notification successfully sent") or "successfully sent" in result:
            print("Done.")
        else:
            print(result)

    def _get_active_config(self) -> Dict[str, str]:
        base_url = self.kv.get("base_url", default=None).unwrap()
        if not base_url:
            base_url = os.environ.get("NTFY_BASE_URL")
        if not base_url:
            base_url = "https://ntfy.sh"

        token = self.kv.get("token", default=None).unwrap()
        if not token:
            token = os.environ.get("NTFY_TOKEN") or os.environ.get("NTFY_AUTH_TOKEN")

        return {
            "base_url": base_url.rstrip("/"),
            "token": token
        }

    def _track_topic(self, topic: str) -> None:
        topics = self.kv.get("topics", default=[]).unwrap()
        if not isinstance(topics, list):
            topics = []
        if topic not in topics:
            topics.append(topic)
            self.kv.set("topics", topics)

    def configure_ntfy(self, base_url: Optional[str] = None, token: Optional[str] = None) -> str:
        """Set overrides in commands.ntfy. Pass 'clear' to fall back to the environment or defaults."""
        msg = []
        if base_url is not None:
            if base_url.lower() == 'clear':
                self.kv.delete("base_url")
                msg.append("base_url cleared")
            else:
                self.kv.set("base_url", base_url)
                msg.append(f"base_url set to '{base_url}'")
        if token is not None:
            if token.lower() == 'clear':
                self.kv.delete("token")
                msg.append("auth token cleared")
            else:
                self.kv.set("token", token)
                msg.append("auth token updated")

        if not msg:
            return "No configuration options were provided. Nothing changed."

        return "Ntfy configuration updated: " + ", ".join(msg)

    def get_config(self) -> str:
        """Show the active ntfy server and masked token.

        KV takes precedence over NTFY_BASE_URL, NTFY_TOKEN and NTFY_AUTH_TOKEN.
        """
        config = self._get_active_config()
        base_url = config["base_url"]
        token = config["token"]

        if self.kv.get("base_url", default=None).unwrap():
            base_url_source = "KV store"
        elif os.environ.get("NTFY_BASE_URL"):
            base_url_source = "environment variable (NTFY_BASE_URL)"
        else:
            base_url_source = "default fallback"

        if self.kv.get("token", default=None).unwrap():
            token_source = "KV store"
        elif os.environ.get("NTFY_TOKEN") or os.environ.get("NTFY_AUTH_TOKEN"):
            token_source = "environment variable (NTFY_TOKEN/NTFY_AUTH_TOKEN)"
        else:
            token_source = "not set"

        if token:
            masked_token = token[:5] + "..." + token[-5:] if len(token) > 10 else "..."
        else:
            masked_token = "None"

        return (
            f"Active ntfy Configuration:\n"
            f"- Base URL: {base_url} (Source: {base_url_source})\n"
            f"- Auth Token: {masked_token} (Source: {token_source})"
        )

    def list_topics(self) -> str:
        """List topics this bot has published to successfully."""
        topics = self.kv.get("topics", default=[]).unwrap()
        if not isinstance(topics, list) or not topics:
            return "No topics have been sent to yet."

        lines = ["Previously Used Topics:"]
        for topic in sorted(topics):
            lines.append(f"- {topic}")
        return "\n".join(lines)

    def send_notification(
        self,
        topic: str,
        message: str,
        title: Optional[str] = None,
        priority: Optional[Union[int, str]] = None,
        tags: Optional[List[str]] = None,
        click: Optional[str] = None,
        actions: Optional[List[Dict[str, Any]]] = None,
        attach: Optional[str] = None,
        filename: Optional[str] = None,
        delay: Optional[str] = None,
        icon: Optional[str] = None,
    ) -> str:
        """Send a push notification on the configured ntfy server.

        Priority is 1–5 or min/low/default/high/max. Delay accepts strings like
        "30min" or "9pm". Attach accepts a URL or a local file path. For an action
        button pass an object like {"action": "view", "label": "Open", "url": "..."} in actions.
        """
        config = self._get_active_config()
        base_url = config["base_url"]
        token = config["token"]

        if not base_url:
            return "Error: ntfy base URL is not configured. Please use configure_ntfy or set NTFY_BASE_URL env var."

        topic = topic.strip()
        if not topic:
            return "Error: Topic cannot be empty."

        is_local_file = False
        if attach and not attach.startswith(("http://", "https://", "ftp://")):
            if os.path.isfile(attach):
                is_local_file = True
            else:
                return f"Error: Attachment file not found at '{attach}'."

        if is_local_file:
            headers = {}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            
            headers["X-Filename"] = (filename or os.path.basename(attach)).encode("utf-8")
            headers["X-Message"] = message.encode("utf-8")
            
            if title:
                headers["X-Title"] = title.encode("utf-8")
            
            if priority is not None:
                resolved_priority = priority
                if isinstance(priority, str):
                    p_lower = priority.lower().strip()
                    mapping = {
                        "min": 1,
                        "low": 2,
                        "default": 3,
                        "normal": 3,
                        "high": 4,
                        "max": 5
                    }
                    if p_lower in mapping:
                        resolved_priority = mapping[p_lower]
                    else:
                        try:
                            resolved_priority = int(p_lower)
                        except ValueError:
                            pass
                headers["X-Priority"] = str(resolved_priority)
            
            if tags:
                if isinstance(tags, str):
                    headers["X-Tags"] = tags.encode("utf-8")
                elif isinstance(tags, list):
                    headers["X-Tags"] = ",".join(tags).encode("utf-8")
            
            if click:
                headers["X-Click"] = click.encode("utf-8")
            
            if delay:
                headers["X-Delay"] = delay.encode("utf-8")
            
            if icon:
                headers["X-Icon"] = icon.encode("utf-8")
                
            if actions:
                action_strings = []
                for action in actions:
                    parts = []
                    for k, v in action.items():
                        parts.append(f"{k}={v}")
                    action_strings.append(", ".join(parts))
                headers["X-Actions"] = "; ".join(action_strings).encode("utf-8")
            
            url = f"{base_url}/{topic}"
            try:
                with open(attach, "rb") as f:
                    response = requests.put(url, data=f, headers=headers, timeout=30)
                response.raise_for_status()
                res_json = response.json()
                msg_id = res_json.get("id", "unknown")
                
                self._track_topic(topic)
                return f"Notification successfully sent to topic '{topic}' (ID: {msg_id}) with attachment."
            except requests.exceptions.HTTPError as e:
                error_details = ""
                try:
                    error_details = f" - Response: {response.text}"
                except Exception:
                    pass
                return f"Failed to send notification to topic '{topic}': HTTP Error {e.response.status_code}{error_details}"
            except Exception as e:
                return f"Failed to send notification to topic '{topic}': {e}"
        
        else:
            payload: Dict[str, Any] = {
                "topic": topic,
                "message": message,
            }

            if title:
                payload["title"] = title

            if priority is not None:
                if isinstance(priority, str):
                    p_lower = priority.lower().strip()
                    mapping = {
                        "min": 1,
                        "low": 2,
                        "default": 3,
                        "normal": 3,
                        "high": 4,
                        "max": 5
                    }
                    if p_lower in mapping:
                        payload["priority"] = mapping[p_lower]
                    else:
                        try:
                            payload["priority"] = int(p_lower)
                        except ValueError:
                            pass
                else:
                    payload["priority"] = priority

            if tags:
                if isinstance(tags, str):
                    payload["tags"] = [t.strip() for t in tags.split(",") if t.strip()]
                elif isinstance(tags, list):
                    payload["tags"] = tags

            if click:
                payload["click"] = click

            if actions:
                payload["actions"] = actions

            if attach:
                payload["attach"] = attach

            if filename:
                payload["filename"] = filename

            if delay:
                payload["delay"] = delay

            if icon:
                payload["icon"] = icon

            headers = {
                "Content-Type": "application/json"
            }
            if token:
                headers["Authorization"] = f"Bearer {token}"

            url = base_url
            try:
                response = requests.post(url, json=payload, headers=headers, timeout=10)
                response.raise_for_status()
                res_json = response.json()
                msg_id = res_json.get("id", "unknown")

                self._track_topic(topic)
                return f"Notification successfully sent to topic '{topic}' (ID: {msg_id})."
            except requests.exceptions.HTTPError as e:
                error_details = ""
                try:
                    error_details = f" - Response: {response.text}"
                except Exception:
                    pass
                return f"Failed to send notification to topic '{topic}': HTTP Error {e.response.status_code}{error_details}"
            except Exception as e:
                return f"Failed to send notification to topic '{topic}': {e}"

@llm.hookimpl
def register_tools(register):
    ntfy_tools = NtfyTools()
    register(ntfy_tools.send_notification, "send_notification")
    register(ntfy_tools.configure_ntfy, "configure_ntfy")
    register(ntfy_tools.get_config, "get_config")
    register(ntfy_tools.list_topics, "list_topics")
