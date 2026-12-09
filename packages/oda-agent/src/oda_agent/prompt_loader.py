"""Versioned Prompt Template Loader for oda-agent LLM nodes."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

DEFAULT_PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"


class PromptLoader:
    """Loads markdown prompt templates from `prompts/*.md` with frontmatter stripping."""

    def __init__(self, prompts_dir: Path | None = None, lang: str | None = None) -> None:
        self.prompts_dir = prompts_dir or DEFAULT_PROMPTS_DIR
        self.lang = lang

    @staticmethod
    def _strip_frontmatter(raw: str) -> str:
        lines = raw.splitlines()
        if not lines or lines[0].strip() != "---":
            return raw.strip()
        for idx, line in enumerate(lines[1:], start=1):
            if line.strip() == "---":
                return "\n".join(lines[idx + 1 :]).strip()
        return raw.strip()

    def load_template(self, name: str) -> str:
        safe_name = Path(name).name
        active_lang = (self.lang or os.getenv("ODA_PROMPT_LANG") or "").strip().lower()
        if active_lang == "zh" and not safe_name.endswith("_zh"):
            zh_target = self.prompts_dir / f"{safe_name}_zh.md"
            if zh_target.exists():
                return self._strip_frontmatter(zh_target.read_text(encoding="utf-8"))
        target = self.prompts_dir / f"{safe_name}.md"
        if not target.exists():
            msg = f"Prompt template '{safe_name}' not found in {self.prompts_dir}"
            raise FileNotFoundError(msg)
        return self._strip_frontmatter(target.read_text(encoding="utf-8"))

    def render(self, name: str, **kwargs: Any) -> str:
        template = self.load_template(name)
        return template.format(**kwargs)
