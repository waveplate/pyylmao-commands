import logging
import os
import re
import time
import uuid
from pathlib import Path
from typing import Optional

import llm
import requests
from pyylmao.kv.backends.sqlite import KvContext

logger = logging.getLogger(__name__)


class TTS(llm.Toolbox):
    name = "TTS Audio & Voice Generator"
    pattern = r"^!tts\s+(.+)$"
    trigger_on = "pubmsg"
    match_field = "text"
    regexes = [
        r"tts",
        r"voice",
        r"speech",
        r"audio",
        r"speak",
        r"talk",
        r"loud",
        r"say",
        r"fishaudio",
    ]

    def __init__(self, event=None, args=None):
        super().__init__()
        self.event = event
        self.args = args or []

    # ---------------------------------------------------------
    # DIRECT CHAT / IRC INTERFACE
    # ---------------------------------------------------------
    def _onload(self):
        raw_input = self.args[0].strip() if self.args else ""
        if not raw_input:
            print("Usage: !tts [voice_id|alias|alias:voice_id] <text>")
            return

        kv = KvContext("commands.tts")
        cooldown_val = kv.get("cooldown", default=0.0).unwrap()
        cooldown = float(cooldown_val) if cooldown_val is not None else 0.0

        last_run_val = kv.get("last_run", default=0.0).unwrap()
        last_run = float(last_run_val) if last_run_val is not None else 0.0

        now = time.time()
        if cooldown > 0 and (now - last_run) < cooldown:
            remaining = int(cooldown - (now - last_run)) + 1
            print(f"TTS is on cooldown. Please wait {remaining}s.")
            return

        voice_id = None
        text = raw_input

        # Check for first token prefix: alias:voice_id, raw 32-hex voice_id, or alias lookup
        tokens = raw_input.split(maxsplit=1)
        if len(tokens) == 2:
            prefix, remaining_text = tokens[0], tokens[1]
            if ":" in prefix:
                alias, vid = prefix.split(":", 1)
                if alias and vid:
                    kv.set(["voices", alias], vid)
                    voice_id = vid
                    text = remaining_text
            elif re.fullmatch(r"[0-9a-fA-F]{32}", prefix):
                voice_id = prefix
                text = remaining_text
            else:
                saved_vid = kv.get(["voices", prefix], default=None).unwrap()
                if saved_vid:
                    voice_id = str(saved_vid)
                    text = remaining_text

        # Update last_run for chat command execution
        kv.set("last_run", now)

        result = self._generate_tts_file(text=text, voice_id=voice_id)
        print(result)

    # ---------------------------------------------------------
    # LLM TOOL INTERFACES
    # ---------------------------------------------------------
    def list_saved_voices(self) -> str:
        """
        List all saved voice aliases and their voice IDs from the key-value store.

        Returns:
            A formatted text list of all saved voice aliases and their IDs.
        """
        voices_data = KvContext("commands.tts").get("voices", default={}).unwrap()
        if not voices_data or not isinstance(voices_data, dict):
            return "No saved voices found in key-value store."

        lines = ["Saved Voices:"]
        for alias, vid in sorted(voices_data.items()):
            lines.append(f"- {alias}: {vid}")
        return "\n".join(lines)

    def search_voices(self, query: str) -> str:
        """
        Search for available voices on Fish Audio by title/keyword.
        Results are sorted by popularity (task_count) and include voice IDs and sample texts.

        Args:
            query: The search term, person's name, character, or voice style to search for.
        """
        query = (query or "").strip()
        if not query:
            return "Error: search query cannot be empty."

        api_key = llm.get_key("fishaudio")
        headers = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        url = "https://api.fish.audio/model"
        params = {
            "sort_by": "task_count",
            "title": query,
            "page_size": 10,
        }

        try:
            response = requests.get(url, params=params, headers=headers, timeout=15)
            if not response.ok:
                return f"Error: Fish Audio API request failed with status {response.status_code}: {response.text[:200]}"

            data = response.json()
            items = data.get("items", [])
            if not items:
                return f"No voices found on Fish Audio matching '{query}'."

            lines = [f"Found {len(items[:10])} voices for '{query}':\n"]
            for idx, item in enumerate(items[:10], start=1):
                vid = item.get("_id", "N/A")
                title = item.get("title", "Untitled")
                default_text = item.get("default_text", "")
                task_count = item.get("task_count", 0)
                like_count = item.get("like_count", 0)

                lines.append(
                    f"{idx}. Title: {title}\n"
                    f"   ID: {vid}\n"
                    f"   Sample Text: {default_text}\n"
                    f"   Usage Count: {task_count}\n"
                    f"   Likes: {like_count}"
                )

            return "\n".join(lines)
        except requests.RequestException as exc:
            logger.error("Failed to connect to Fish Audio API: %s", exc)
            return f"Error: Failed to connect to Fish Audio API: {exc}"
        except Exception as exc:
            logger.error("Failed to parse Fish Audio API response: %s", exc)
            return f"Error: Failed to parse Fish Audio API response: {exc}"

    def save_voice(self, alias: str, voice_id: str, overwrite: bool = False) -> str:
        """
        Save a voice alias and ID to the key-value store for future TTS generation.

        Args:
            alias: Short name or identifier for the voice (e.g. 'attenborough', 'glados').
            voice_id: The Fish Audio voice model ID (e.g. 32-character hex ID).
            overwrite: Whether to overwrite if the alias already exists. Defaults to False.
        """
        alias = (alias or "").strip()
        voice_id = (voice_id or "").strip()

        if not alias:
            return "Error: voice alias cannot be empty."
        if not voice_id:
            return "Error: voice_id cannot be empty."

        kv = KvContext("commands.tts")
        existing = kv.get(["voices", alias], default=None).unwrap()

        if existing and not overwrite:
            return (
                f"Error: Voice alias '{alias}' already exists with ID '{existing}'. "
                f"Pass overwrite=True if you want to replace it."
            )

        kv.set(["voices", alias], voice_id)
        if existing:
            return f"Successfully updated voice alias '{alias}' from '{existing}' to '{voice_id}'."
        return f"Successfully saved voice alias '{alias}' with ID '{voice_id}'."

    def generate_tts_audio(self, text: str, voice_alias: str) -> str:
        """
        Generate text-to-speech audio MP3 using a saved voice alias and return the public URL.

        Args:
            text: The message or script to speak aloud.
            voice_alias: The saved voice alias to use (must be saved in key-value store first via save_voice or list_saved_voices).
        """
        text = (text or "").strip()
        voice_alias = (voice_alias or "").strip()

        if not text:
            return "Error: text cannot be empty."
        if not voice_alias:
            return "Error: voice_alias cannot be empty."

        kv = KvContext("commands.tts")
        voice_id = kv.get(["voices", voice_alias], default=None).unwrap()
        if not voice_id:
            return (
                f"Error: Voice alias '{voice_alias}' is not saved in the voice library. "
                "Use search_voices to find a voice, then save_voice to save it under an alias before generating audio."
            )

        return self._generate_tts_file(text=text, voice_id=str(voice_id))

    # ---------------------------------------------------------
    # INTERNAL HELPERS
    # ---------------------------------------------------------
    def _generate_tts_file(self, text: str, voice_id: Optional[str] = None) -> str:
        kv = KvContext("commands.tts")
        try:
            www_root = kv.get("www_root").expect(str).strip()
            base_url = kv.get("base_url").expect(str).strip()
        except Exception as exc:
            return f"Error: commands.tts configuration missing (www_root / base_url): {exc}"

        output_dir = Path(www_root).expanduser()
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return f"Error: could not create output directory {output_dir}: {exc}"

        filename = f"{uuid.uuid4().hex}.mp3"
        output_path = output_dir / filename

        api_key = llm.get_key("openrouter")
        if not api_key:
            return "Error: OpenRouter API key ('openrouter') not configured."

        payload = {
            "model": "fish-audio/s2.1-pro-free:free",
            "input": text,
            "response_format": "mp3",
        }
        if voice_id:
            payload["voice"] = voice_id

        try:
            response = requests.post(
                "https://openrouter.ai/api/v1/audio/speech",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=120,
            )
            if not response.ok:
                return f"Error: OpenRouter TTS request failed ({response.status_code}): {response.text[:200]}"
            output_path.write_bytes(response.content)
            return base_url.format(filename=filename)
        except requests.RequestException as exc:
            logger.error("TTS request failed: %s", exc)
            return f"Error: OpenRouter TTS request failed: {exc}"
        except OSError as exc:
            logger.error("Could not write TTS audio file: %s", exc)
            return f"Error: Could not write audio file: {exc}"


@llm.hookimpl
def register_tools(register):
    tts = TTS()
    register(tts.list_saved_voices, "list_saved_voices")
    register(tts.search_voices, "search_voices")
    register(tts.save_voice, "save_voice")
    register(tts.generate_tts_audio, "generate_tts_audio")
