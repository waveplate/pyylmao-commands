import time
import re
import json
import os
import subprocess
from pathlib import Path
from typing import Optional, Any, List, Dict
import llm
from pyylmao.config import BASE_DIR
from pyylmao.kv.backends.sqlite import KvContext

SKILLS_PATH = BASE_DIR / 'wiki' / 'skills'

class SkillTools(llm.Toolbox):
    name = "LLM Skill Tool"
    regexes = [r'skill', r'learn', r'wiki']

    def __init__(self):
        super().__init__()
        # Ensure the directory exists
        SKILLS_PATH.mkdir(parents=True, exist_ok=True)

    def _git_commit(self, file_path: Path, message: str) -> str:
        """
        Helper to add and commit changes to the local git repository.
        """
        try:
            # git add
            subprocess.run(
                ["git", "add", str(file_path)], 
                cwd=SKILLS_PATH, 
                check=True, 
                capture_output=True, 
                text=True
            )
            # git commit
            result = subprocess.run(
                ["git", "commit", "-m", message], 
                cwd=SKILLS_PATH, 
                capture_output=True, 
                text=True
            )

            if result.returncode == 0:
                return " and committed to git."
            elif "nothing to commit" in result.stdout or "nothing to commit" in result.stderr:
                return " (no changes to commit)."
            else:
                return f" but git commit failed: {result.stderr.strip()}"
        except Exception as e:
            return f" but git commit failed: {str(e)}"

    def read_skill(self, name: str) -> str:
        """Read one local guide by filename stem when you need worked examples or exact lookup tables."""
        name = name.removesuffix('.md')
        file_path = SKILLS_PATH / f"{name}.md"

        if not file_path.exists():
            return f"Error: Skill '{name}' not found."

        try:
            return file_path.read_text(encoding='utf-8')
        except Exception as e:
            return f"Error reading skill '{name}': {str(e)}"

    def list_skills(self) -> str:
        """List the guide names accepted by read_skill."""
        try:
            skills = [f.stem for f in SKILLS_PATH.glob('*.md')]
            if not skills:
                return "No skills found."
            return "\n".join(skills)
        except Exception as e:
            return f"Error listing skills: {str(e)}"

    def query_skills(self, query: str) -> str:
        """Find guides with a case-insensitive literal match. Returns up to three matching lines per guide."""
        results = []
        try:
            for file_path in SKILLS_PATH.glob('*.md'):
                content = file_path.read_text(encoding='utf-8')
                if query.lower() in content.lower():
                    lines = content.splitlines()
                    matches = [line.strip() for line in lines if query.lower() in line.lower()]
                    results.append(f"--- {file_path.stem} ---\n" + "\n".join(matches[:3]))

            if not results:
                return f"No skills found matching '{query}'."
            return "\n\n".join(results)
        except Exception as e:
            return f"Error querying skills: {str(e)}"

    def create_skill(self, name: str, content: str) -> str:
        """Create and commit a Markdown guide in wiki/skills."""
        name = name.removesuffix('.md')
        file_path = SKILLS_PATH / f"{name}.md"

        if file_path.exists():
            return f"Error: Skill '{name}' already exists. Use update_skill to modify it."

        try:
            file_path.write_text(content, encoding='utf-8')
            git_msg = self._git_commit(file_path, f"Create skill: {name}")
            return f"Successfully created skill '{name}'{git_msg}"
        except Exception as e:
            return f"Error creating skill '{name}': {str(e)}"

    def update_skill(self, name: str, content: str) -> str:
        """Replace and commit an existing guide. Supply the entire Markdown page."""
        name = name.removesuffix('.md')
        file_path = SKILLS_PATH / f"{name}.md"

        if not file_path.exists():
            return f"Error: Skill '{name}' does not exist. Use create_skill to create it."

        try:
            file_path.write_text(content, encoding='utf-8')
            git_msg = self._git_commit(file_path, f"Update skill: {name}")
            return f"Successfully updated skill '{name}'{git_msg}"
        except Exception as e:
            return f"Error updating skill '{name}': {str(e)}"

@llm.hookimpl
def register_tools(register):
    skilltools = SkillTools()
    register(skilltools.read_skill, "read_skill")
    register(skilltools.list_skills, "list_skills")
    register(skilltools.query_skills, "query_skills")
    register(skilltools.create_skill, "create_skill")
    register(skilltools.update_skill, "update_skill")
