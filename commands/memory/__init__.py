import time
import re
import json
import datetime
import dateparser
from typing import Optional, Any, List, Dict

import llm
from pyylmao.kv.backends.sqlite import KvContext

# Constants
MAX_MEMORIES = 100
MAX_MEMORY_LENGTH = 5000  # characters
DEFAULT_EXPIRY_DAYS = 365

class MemoryTools(llm.Toolbox):
    name = "LLM Memory Tool"
    regexes = [r'remember', r'recall', r'memory', r'forget', r'note']

    def __init__(self):
        self.kv = KvContext('commands.memory')
        super().__init__()

    def _get_index(self) -> List[str]:
        return self.kv.get('index', default=[]).expect()

    def _save_index(self, index: List[str]):
        # Deduplicate and sort
        index = sorted(list(set(index)))
        self.kv.set('index', index)

    def _parse_expiry(self, expiry_input: Optional[str]) -> Optional[str]:
        """
        Parses an expiry string into an ISO 8601 date string using the dateparser library.
        Supports natural language like "tomorrow", "in 1 week", "next month", etc.
        """
        if not expiry_input:
            return None

        try:
            # dateparser.parse handles natural language and returns a datetime object
            dt = dateparser.parse(expiry_input, settings={'PREFER_DATES_FROM': 'future'})
            if dt:
                return dt.isoformat()
        except Exception:
            pass

        return None

    def remember(self, memories: List[Dict[str, Any]]) -> str:
        """
        Creates or updates memories in batch.
        Args:

            type: List[Dict[str, Any]]

            A list of dictionaries, each containing:
                - 'key': (str) Unique identifier for the memory.
                - 'value': (str) The content of the memory.
                - 'expiry': (Optional[str]) expiry date (ISO 8601 or natural language like "tomorrow", "in 1 week").
        Returns:
            A status string describing the result.
        """
        index = self._get_index()
        current_count = len(index)
        results = []

        for item in memories:
            key = item.get('key')
            value = item.get('value')
            expiry_raw = item.get('expiry')

            if not key or not value:
                results.append(f"Skipped invalid item (missing key or value): {item}")
                continue

            if len(str(value)) > MAX_MEMORY_LENGTH:
                results.append(f"Skipped key '{key}': value too long (> {MAX_MEMORY_LENGTH} chars)")
                continue

            parsed_expiry = self._parse_expiry(expiry_raw)
            expiry_msg = ""
            if expiry_raw and not parsed_expiry:
                expiry_msg = f" (Warning: Could not parse expiry '{expiry_raw}'. Stored without expiry.)"
            elif parsed_expiry:
                expiry_msg = f" (Expires: {parsed_expiry})"

            if key not in index:
                if current_count >= MAX_MEMORIES:
                    results.append(f"Failed to add '{key}': Max memory limit ({MAX_MEMORIES}) reached.")
                    continue
                index.append(key)
                current_count += 1

            # Store memory object
            memory_obj = {
                'content': value,
                'created_at': time.time(),
                'expiry': parsed_expiry
            }
            try:
                self.kv.set(key, memory_obj)
                results.append(f"Stored '{key}'{expiry_msg}.")
            except Exception as e:
                results.append(f"Failed to store memory identified by {key}: {repr(e)}")

        self._save_index(index)
        return "\n".join(results)

    def forget(self, keys: List[str]) -> str:
        """
        Deletes memories by key in batch.

        Arg:
            type: List[str]
            A list of memory keys to delete.

        Returns:
            A status string.
        """
        index = self._get_index()
        deleted_count = 0
        delete_fail = {}
        not_found = []

        for key in keys:
            if key in index:
                index.remove(key)
                try:
                    self.kv.delete(key)
                    deleted_count += 1
                except Exception as e:
                    delete_fail[key] = repr(e)
            else:
                not_found.append(key)

        self._save_index(index)

        msg = f"Deleted {deleted_count} memories.\n"
        for key, value in delete_fail.items():
            msg += f"[key={key}] error: {value}\n"
        if not_found:
            msg += f"Could not find: {', '.join(not_found)}\n"
        return msg

    def search(self, queries: List[str]) -> str:
        """
        Searches memories using multiple regular expressions in batch.

        Arg:
            type: List[str]
            A list of regex strings

        Returns:
            A formatted string of matching memories (key: value).
        """
        index = self._get_index()
        matches = {}

        # Compile regexes
        patterns = []
        for q in queries:
            try:
                patterns.append(re.compile(q, re.IGNORECASE))
            except re.error as e:
                return f"Error compiling regex '{q}': {e}"

        if not patterns:
            return "No valid search patterns provided."

        # Search
        for key in index:
            mem_data = self.kv.get(key, default=None).expect()
            if not mem_data or not isinstance(mem_data, dict):
                continue

            content = mem_data.get('content', '')
            # Search in both key and content
            text_to_search = f"{key}\n{content}"

            for pattern in patterns:
                if pattern.search(text_to_search):
                    matches[key] = content
                    break # Matched one pattern, add to results

        if not matches:
            return "No memories found matching the provided patterns."

        # Format output
        output = ["Found matches:"]
        for k, v in matches.items():
            output.append(f"[{k}]: {v}")

        return "\n".join(output)

    def _housekeeping(self) -> str:
        index = self._get_index()
        now = datetime.datetime.now()
        deleted = []

        for key in index:
            mem_data = self.kv.get(key, default=None).expect()
            if not mem_data or not isinstance(mem_data, dict):
                continue

            expiry_str = mem_data.get('expiry')
            if expiry_str:
                try:
                    # Try parsing ISO format YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS
                    expiry_date = datetime.datetime.fromisoformat(expiry_str)
                    if now > expiry_date:
                        deleted.append(key)
                except ValueError:
                    # If date parsing fails, ignore or log?
                    # We'll ignore to be safe and not delete valid data due to format errors
                    pass

        if not deleted:
            return "Housekeeping complete. No expired memories found."

        # Perform deletion
        for key in deleted:
            index.remove(key)
            self.kv.set(key, default=None).expect()

        self._save_index(index)
        return f"Housekeeping complete. Deleted {len(deleted)} expired memories: {', '.join(deleted)}"

@llm.hookimpl
def register_tools(register):
    memtools = MemoryTools()
    register(memtools.remember, "remember")
    register(memtools.forget, "forget")
    register(memtools.search, "search_memories")
