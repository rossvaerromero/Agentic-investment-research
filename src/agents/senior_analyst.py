"""
Senior Analyst — Chief Research Officer.

Receives the Coordinator's package and produces the final SeniorAnalystOutput:
  - rating, conviction, one-line thesis
  - markdown_body (institutional-quality report)
  - citation appendix

This is a single Opus call. The markdown_body is what gets rendered to PDF
in M6.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Optional

import config as cfg
from src.agents.base_agent import BaseAgent
from src.tools.schemas import SeniorAnalystOutput, Citation


class SeniorAnalyst(BaseAgent):
    NAME = "senior_analyst"
    SYSTEM_INTRO = (
        "You are the Senior Analyst (Chief Research Officer). Your output "
        "IS the final research note the firm's director reads to make "
        "investment decisions. Synthesize the specialist package into "
        "institutional-quality markdown following the structure below. "
        "Reconcile tensions explicitly, lead with the bottom line, and "
        "cite every numerical claim."
    )
    MAX_OUTPUT_TOKENS = 8000  # Senior writes long-form

    def __init__(self):
        model = getattr(cfg.FIRM.models, "senior", "claude-opus-4-6")
        super().__init__(self.NAME, model, max_output_tokens=self.MAX_OUTPUT_TOKENS)

    def run(self, coordinator_package: dict, question: str) -> Optional[SeniorAnalystOutput]:
        """Synthesise the Coordinator's package into the final report."""
        system = self._build_system_prompt()
        user   = self._format_user_message(coordinator_package, question)

        result = self.call_validated(system, user, SeniorAnalystOutput,
                                     max_tokens=self.MAX_OUTPUT_TOKENS,
                                     max_retries=1)
        if result is None:
            self.log("Senior produced unvalidatable output", logging.ERROR)
            return None

        # Attach the cost summary to the output
        cost_by_agent: dict[str, float] = {}
        for entry in BaseAgent.call_log:
            cost_by_agent[entry["agent"]] = cost_by_agent.get(entry["agent"], 0.0) + entry["cost"]
        cost_by_agent["__total__"] = BaseAgent.session_cost
        result.cost_summary = cost_by_agent

        return result

    def _build_system_prompt(self) -> str:
        skill_path = cfg.PROJECT_DIR / "src" / "agents" / "skills" / "senior" / "senior_analyst.md"
        if not skill_path.exists():
            self.log(f"Skill file missing: {skill_path}", logging.WARNING)
            return self.SYSTEM_INTRO
        skill = skill_path.read_text(encoding="utf-8")
        return f"{self.SYSTEM_INTRO}\n\n---\n\n{skill}"

    def _format_user_message(self, pkg: dict, question: str) -> str:
        # Inline all specialist outputs (already pydantic dumps) + raw data + Coordinator notes.
        try:
            specialist_section = json.dumps(pkg.get("specialist_outputs") or {},
                                            indent=2, default=str)
        except Exception as e:
            self.log(f"specialist serialisation failed: {e}", logging.WARNING)
            specialist_section = str(pkg.get("specialist_outputs"))

        try:
            raw_section = json.dumps(pkg.get("raw_data") or {},
                                     indent=2, default=str)
            # Cap raw section to prevent context blow-up
            if len(raw_section) > 12000:
                raw_section = raw_section[:12000] + "\n... [TRUNCATED — raw data window exceeded 12k chars]"
        except Exception as e:
            self.log(f"raw_data serialisation failed: {e}", logging.WARNING)
            raw_section = str(pkg.get("raw_data"))[:8000]

        coord_summary = pkg.get("coordinator_summary") or "(no coordinator summary provided)"
        finalized = pkg.get("finalized", False)
        n_iters = pkg.get("iterations_used", "unknown")

        return (
            f"## Research question\n\n{question}\n\n"
            f"## Coordinator's summary\n\n{coord_summary}\n\n"
            f"_Coordinator completed in {n_iters} iterations. "
            f"finalize_for_senior was called: {finalized}._\n\n"
            f"## Specialist outputs\n\n"
            f"Each specialist returned a structured pydantic dump. If a specialist was "
            f"invoked multiple times, you'll see a list of results.\n\n"
            f"```json\n{specialist_section}\n```\n\n"
            f"## Raw data snapshots (most recent per tool)\n\n"
            f"These are the most recent results of tool calls the Coordinator made. "
            f"Use these for verifying any number you cite.\n\n"
            f"```json\n{raw_section}\n```\n\n"
            f"## Your task\n\n"
            f"Synthesize the above into the final research note following "
            f"the 11-section structure in your skill template. Return the "
            f"SeniorAnalystOutput JSON as your sole output."
        )
