"""SpecialistAgent: shared base for the 6 specialist analysts.

Each specialist:
  - Loads a skill template from src/skills/<SKILL_FILE>
  - Builds a system prompt = SYSTEM_INTRO + skill template
  - Accepts a data package from the Coordinator + the research question
  - Returns a pydantic-validated output of type SCHEMA, or None on failure

Subclasses set four class attributes (NAME, SCHEMA, SKILL_FILE, SYSTEM_INTRO)
and inherit everything else.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Optional, Type

import config as cfg
from src.agents.base_agent import BaseAgent


class SpecialistAgent(BaseAgent):
    """Base class for the 6 specialist analysts (Fundamentals, Valuation,
    Macro, Sentiment, Risk, Knowledge)."""

    # ── Subclass overrides ────────────────────────────────────────────
    NAME: str = "specialist"
    SCHEMA: Optional[Type] = None
    AGENT_DIR: str = ""              # subfolder under src/agents/skills/<here>/
    SKILL_FILE: str = ""             # single skill file (back-compat)
    SKILL_FILES: list[str] = []      # OR a list of skill files to concatenate
    SYSTEM_INTRO: str = ""
    MAX_OUTPUT_TOKENS: int = 1500

    def __init__(self):
        model = getattr(cfg.FIRM.models, "agents", "claude-sonnet-4-6")
        super().__init__(name=self.NAME, model=model,
                         max_output_tokens=self.MAX_OUTPUT_TOKENS)

    # ── Public entry point ────────────────────────────────────────────
    def run(self, data_package: dict, question: str):
        """Run the specialist on the given data package.

        Returns: pydantic model instance of type SCHEMA, or None if validation
        fails after retry. Caller (Coordinator) decides degradation behaviour.
        """
        if self.SCHEMA is None:
            self.log("SCHEMA not configured on subclass", logging.ERROR)
            return None

        system = self._build_system_prompt()
        user   = self._format_user_message(data_package, question)
        result = self.call_validated(system, user, self.SCHEMA,
                                     max_tokens=self.MAX_OUTPUT_TOKENS,
                                     max_retries=1)
        if result is None:
            self.log("specialist returned None after retries", logging.WARNING)
        return result

    # ── Internals ─────────────────────────────────────────────────────
    def _build_system_prompt(self) -> str:
        """Concatenate SYSTEM_INTRO + each skill .md file from this agent's
        skills directory. Supports a single SKILL_FILE OR a list SKILL_FILES."""
        skills_dir = cfg.PROJECT_DIR / "src" / "agents" / "skills" / self.AGENT_DIR

        files: list[str] = []
        if self.SKILL_FILES:
            files.extend(self.SKILL_FILES)
        if self.SKILL_FILE and self.SKILL_FILE not in files:
            files.append(self.SKILL_FILE)

        if not files:
            self.log("No skill files configured", logging.WARNING)
            return self.SYSTEM_INTRO

        chunks = []
        for fname in files:
            p = skills_dir / fname
            if not p.exists():
                self.log(f"Skill file missing: {p}", logging.WARNING)
                continue
            chunks.append(p.read_text(encoding="utf-8"))

        if not chunks:
            return self.SYSTEM_INTRO

        body = "\n\n---\n\n".join(chunks)
        if self.SYSTEM_INTRO:
            return f"{self.SYSTEM_INTRO}\n\n---\n\n{body}"
        return body

    def _format_user_message(self, data_package: Any, question: str) -> str:
        """Render the user message: research question + data package as JSON."""
        try:
            pkg_str = json.dumps(data_package, indent=2, default=str)
        except Exception as e:
            self.log(f"data package serialisation failed: {e}", logging.WARNING)
            pkg_str = str(data_package)

        return (
            f"## Research question\n\n{question}\n\n"
            f"## Data package from Coordinator\n\n"
            f"```json\n{pkg_str}\n```\n\n"
            f"Apply your methodology to this data package and return the "
            f"schema-compliant JSON object as your sole output."
        )
