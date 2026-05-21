"""BaseAgent: shared infrastructure for all agents.

Provides:
  - Anthropic SDK call wrapper with cost tracking
  - Haiku-based compress() helper to keep agent outputs under token limits
  - call_json() with robust fallback parsing + raw-response logging
  - call_with_tools() — ReAct loop using Anthropic tool_use for the Coordinator
  - call_validated() — pydantic-validated structured output with one retry
  - Cost-ceiling helpers tied to firm_config.research.max_cost_per_run
  - Per-agent logging with name prefix
  - Class-level session_cost accumulator
"""
from __future__ import annotations

import json
import logging
import re
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional, Type

import config as cfg

# ── Models ─────────────────────────────────────────────────────────────────
# Source of truth is firm_config.yml (cfg.FIRM.models.*). These constants
# remain for backwards compat and for code that wants to refer to a tier
# without going through config.
HAIKU  = "claude-haiku-4-5-20251001"
SONNET = "claude-sonnet-4-6"
OPUS   = "claude-opus-4-6"

# Pricing per 1M tokens (USD). From Anthropic pricing page.
PRICING = {
    HAIKU:  {"input": 1.0,  "output": 5.0},
    SONNET: {"input": 3.0,  "output": 15.0},
    OPUS:   {"input": 5.0,  "output": 25.0},
}


# ── Logging setup (idempotent) ─────────────────────────────────────────────
def _setup_research_logger() -> logging.Logger:
    cfg.LOGS_DIR.mkdir(parents=True, exist_ok=True)
    log_path = cfg.LOGS_DIR / "research.log"
    log = logging.getLogger("research")
    if log.handlers:
        return log
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s  %(levelname)-7s  %(name)s — %(message)s")
    fh = logging.FileHandler(log_path, encoding="utf-8")
    fh.setLevel(logging.INFO)
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stderr)
    sh.setLevel(logging.WARNING)
    sh.setFormatter(fmt)
    log.addHandler(fh)
    log.addHandler(sh)
    log.propagate = False
    return log


_RESEARCH_LOG = _setup_research_logger()


def _strip_json_fences(text: str) -> str:
    """Strip ```json ... ``` or ``` ... ``` fences if present."""
    s = (text or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json|JSON)?\n?", "", s)
        s = re.sub(r"\n?```\s*$", "", s)
    return s.strip()


# ── BaseAgent ──────────────────────────────────────────────────────────────
class BaseAgent:
    """Base class for every agent."""

    # Class-level cost accumulator for the whole session.
    session_cost: float = 0.0
    call_log: list[dict] = []  # one entry per API call

    def __init__(self, name: str, model: str, max_output_tokens: int = 500):
        self.name = name
        self.model = model
        self.max_output_tokens = max_output_tokens
        self._log = _RESEARCH_LOG
        self._client = None  # lazy

    # ── logging ────────────────────────────────────────────────────────
    def log(self, message: str, level: int = logging.INFO) -> None:
        self._log.log(level, "[%s] %s", self.name, message)

    # ── client (lazy) ──────────────────────────────────────────────────
    def _get_client(self):
        if self._client is None:
            if not getattr(cfg, "ANTHROPIC_API_KEY", None):
                raise RuntimeError("ANTHROPIC_API_KEY not set in .env")
            from anthropic import Anthropic
            self._client = Anthropic(api_key=cfg.ANTHROPIC_API_KEY)
        return self._client

    # ── cost accounting ────────────────────────────────────────────────
    def _record_cost(self, resp) -> float:
        """Add this response's cost to the session accumulator. Returns cost."""
        usage = getattr(resp, "usage", None)
        in_tok  = getattr(usage, "input_tokens", 0) or 0
        out_tok = getattr(usage, "output_tokens", 0) or 0
        price = PRICING.get(self.model, {"input": 0.0, "output": 0.0})
        cost = (in_tok * price["input"] + out_tok * price["output"]) / 1_000_000
        BaseAgent.session_cost += cost
        BaseAgent.call_log.append({
            "agent": self.name, "model": self.model,
            "in_tok": in_tok, "out_tok": out_tok, "cost": cost,
        })
        return cost

    @classmethod
    def cost_status(cls) -> dict:
        """Snapshot of running cost vs configured ceilings."""
        hard = float(getattr(cfg.FIRM.research, "max_cost_per_run", 2.0))
        soft_pct = float(getattr(cfg.FIRM.research, "cost_soft_limit_pct", 0.9))
        soft = hard * soft_pct
        return {
            "current": cls.session_cost,
            "soft_limit": soft,
            "hard_limit": hard,
            "fraction_of_hard": (cls.session_cost / hard) if hard > 0 else 0.0,
            "soft_reached": cls.session_cost >= soft,
            "hard_reached": cls.session_cost >= hard,
        }

    @classmethod
    def soft_limit_reached(cls) -> bool:
        return cls.cost_status()["soft_reached"]

    @classmethod
    def hard_limit_reached(cls) -> bool:
        return cls.cost_status()["hard_reached"]

    # ── core LLM call (no tools) ───────────────────────────────────────
    def call_claude(
        self,
        system_prompt: str,
        user_message: str,
        max_tokens: Optional[int] = None,
    ) -> str:
        """Single Anthropic call without tools. Returns response text or error marker."""
        if not getattr(cfg, "ANTHROPIC_API_KEY", None):
            self.log("ANTHROPIC_API_KEY missing", logging.ERROR)
            return "[ERROR: ANTHROPIC_API_KEY not set]"
        if BaseAgent.hard_limit_reached():
            self.log(f"HARD cost limit reached (${BaseAgent.session_cost:.4f}); skipping call",
                     logging.WARNING)
            return f"[ERROR: cost ceiling exceeded ${BaseAgent.session_cost:.4f}]"

        max_tok = int(max_tokens or self.max_output_tokens)
        try:
            client = self._get_client()
            resp = client.messages.create(
                model=self.model,
                max_tokens=max_tok,
                system=system_prompt,
                messages=[{"role": "user", "content": user_message}],
            )
            text = self._extract_text(resp)
            cost = self._record_cost(resp)
            in_tok = getattr(resp.usage, "input_tokens", 0)
            out_tok = getattr(resp.usage, "output_tokens", 0)
            self.log(f"call ok | model={self.model} | in={in_tok} out={out_tok} "
                     f"cost=${cost:.5f} | running=${BaseAgent.session_cost:.5f}")
            return text or "[ERROR: empty response]"
        except Exception as e:
            self.log(f"call FAILED: {e}", logging.ERROR)
            self._log.error("[%s] traceback:\n%s", self.name, traceback.format_exc())
            return f"[ERROR: {e}]"

    @staticmethod
    def _extract_text(resp) -> str:
        """Concatenate all text content blocks from a response."""
        out_parts = []
        for block in (getattr(resp, "content", None) or []):
            if getattr(block, "type", None) == "text":
                out_parts.append(getattr(block, "text", "") or "")
        return "\n".join(out_parts).strip()

    # ── JSON helper with robust fallback ───────────────────────────────
    def call_json(
        self,
        system_prompt: str,
        user_message: str,
        fallback: dict,
        max_tokens: Optional[int] = None,
    ) -> dict:
        """Call Claude expecting JSON. On parse failure, log raw response and
        return `fallback` dict with `FALLBACK_SCHEMA_USED: true` marker."""
        raw = self.call_claude(system_prompt, user_message, max_tokens=max_tokens)
        cleaned = _strip_json_fences(raw)
        try:
            parsed = json.loads(cleaned)
            if not isinstance(parsed, dict):
                raise ValueError(f"expected JSON object, got {type(parsed).__name__}")
            self.log("call_json: parsed OK")
            return parsed
        except Exception as e:
            ts = datetime.now().isoformat(timespec="seconds")
            self.log(f"call_json: PARSE FAILED ({e}). Raw response (timestamp={ts}):\n{raw}",
                     logging.WARNING)
            fb = dict(fallback)
            fb["FALLBACK_SCHEMA_USED"] = True
            fb["fallback_reason"] = str(e)
            fb["fallback_timestamp"] = ts
            return fb

    # ── pydantic-validated structured output ──────────────────────────
    def call_validated(
        self,
        system_prompt: str,
        user_message: str,
        schema_class: Type,
        max_tokens: Optional[int] = None,
        max_retries: int = 1,
    ):
        """Call Claude, expect JSON matching `schema_class` (a pydantic BaseModel).

        On parse/validation failure, retry up to `max_retries` times with a
        stronger format reminder. Returns the parsed model instance, or None
        if all attempts fail (caller decides how to degrade).

        Includes the schema JSON in the system prompt so the model knows the
        exact contract.
        """
        from src.tools.schemas import validate_or_none

        schema_dict = schema_class.model_json_schema()
        schema_str = json.dumps(schema_dict, indent=2)

        full_system = (
            f"{system_prompt}\n\n"
            "## Output format\n\n"
            "Return ONLY a single JSON object that validates against this schema. "
            "Do not include prose, markdown fences, or commentary outside the JSON.\n\n"
            f"Schema:\n```json\n{schema_str}\n```\n"
        )

        for attempt in range(max_retries + 1):
            raw = self.call_claude(full_system, user_message, max_tokens=max_tokens)
            cleaned = _strip_json_fences(raw)
            obj = validate_or_none(cleaned, schema_class)
            if obj is not None:
                self.log(f"call_validated: OK on attempt {attempt + 1}")
                return obj
            self.log(f"call_validated: validation FAILED on attempt {attempt + 1}. "
                     f"Raw: {raw[:200]}...", logging.WARNING)
            # Strengthen the next prompt
            user_message = (
                user_message
                + "\n\nNOTE: Your previous response did not validate against the schema. "
                "Return ONLY a single JSON object matching the schema exactly. No prose."
            )

        self.log("call_validated: all attempts failed, returning None", logging.ERROR)
        return None

    # ── ReAct loop with tool_use ──────────────────────────────────────
    def call_with_tools(
        self,
        system_prompt: str,
        user_message: str,
        tools: list[dict],
        tool_handlers: dict[str, Callable],
        max_iterations: int = 12,
        max_tokens_per_turn: int = 4000,
    ) -> tuple[str, list[dict]]:
        """Run a ReAct loop using Anthropic's native tool_use.

        Args:
            system_prompt: System message for the agent.
            user_message:  First user turn (the task / question).
            tools:         List of Anthropic tool definitions. May mix client-side
                          (need a handler in tool_handlers) and server-side (like
                          web_search — Anthropic executes inline, no handler needed).
            tool_handlers: {tool_name: callable}. The callable receives the tool's
                          `input` dict as kwargs and must return a JSON-serialisable
                          object (will be json.dumps'd before being sent back).
            max_iterations: Hard cap on loop iterations to prevent runaway agents.
            max_tokens_per_turn: max_tokens for each individual Anthropic call.

        Returns:
            (final_text, full_messages_history) — final_text is what the assistant
            said in its last (non-tool_use) turn; messages_history is the full
            conversation for debugging or feeding into a Senior summariser.
        """
        if not getattr(cfg, "ANTHROPIC_API_KEY", None):
            self.log("ANTHROPIC_API_KEY missing", logging.ERROR)
            return "[ERROR: ANTHROPIC_API_KEY not set]", []

        messages: list[dict] = [{"role": "user", "content": user_message}]
        nudge_injected = False
        last_text = ""

        for iteration in range(max_iterations):
            # ── Cost guard ────────────────────────────────────────────
            if BaseAgent.hard_limit_reached():
                self.log(f"HARD cost limit reached at iteration {iteration}, terminating loop",
                         logging.WARNING)
                last_text = (last_text or "") + (
                    f"\n\n[COST CEILING REACHED: ${BaseAgent.session_cost:.4f} of "
                    f"${cfg.FIRM.research.max_cost_per_run:.2f}. Terminating early.]")
                break

            if BaseAgent.soft_limit_reached() and not nudge_injected:
                self.log(f"SOFT cost limit reached at iteration {iteration}, "
                         "nudging assistant to wrap up", logging.WARNING)
                messages.append({
                    "role": "user",
                    "content": ("BUDGET NOTE: 90% of the cost ceiling has been used. "
                                "Stop gathering new data. Finalize your analysis "
                                "using only what you have. No more tool calls."),
                })
                nudge_injected = True

            # ── Make the call ─────────────────────────────────────────
            try:
                client = self._get_client()
                resp = client.messages.create(
                    model=self.model,
                    max_tokens=max_tokens_per_turn,
                    system=system_prompt,
                    tools=tools,
                    messages=messages,
                )
            except Exception as e:
                self.log(f"call_with_tools iteration {iteration} FAILED: {e}",
                         logging.ERROR)
                self._log.error("[%s] traceback:\n%s", self.name, traceback.format_exc())
                last_text = f"[ERROR: {e}]"
                break

            self._record_cost(resp)
            in_tok = getattr(resp.usage, "input_tokens", 0)
            out_tok = getattr(resp.usage, "output_tokens", 0)
            stop = getattr(resp, "stop_reason", None)
            self.log(f"iter {iteration} | stop={stop} | in={in_tok} out={out_tok} "
                     f"cost_running=${BaseAgent.session_cost:.5f}")

            # Always append the assistant turn to history
            messages.append({"role": "assistant", "content": resp.content})

            # Capture any text content as the "current" final text
            text = self._extract_text(resp)
            if text:
                last_text = text

            # ── Terminal stop reasons ─────────────────────────────────
            if stop != "tool_use":
                # end_turn, max_tokens, refusal, etc. — done
                return last_text, messages

            # ── Dispatch client-side tool calls ───────────────────────
            tool_results = []
            for block in resp.content:
                if getattr(block, "type", None) != "tool_use":
                    continue
                tool_name = getattr(block, "name", "")
                tool_input = getattr(block, "input", {}) or {}
                tool_id = getattr(block, "id", "")

                if tool_name not in tool_handlers:
                    # Server-side tool (web_search etc.) — Anthropic handled it
                    # inline; nothing for us to dispatch. Skip.
                    self.log(f"server-side tool '{tool_name}' invoked (no handler needed)")
                    continue

                try:
                    self.log(f"calling tool: {tool_name}({list(tool_input.keys())})")
                    result = tool_handlers[tool_name](**tool_input)
                    result_text = json.dumps(result, default=str)
                    # Cap to prevent context bloat
                    if len(result_text) > 8000:
                        result_text = result_text[:8000] + "\n... [TRUNCATED]"
                except Exception as e:
                    self.log(f"tool {tool_name} FAILED: {e}", logging.WARNING)
                    result_text = json.dumps({"error": str(e), "tool": tool_name})

                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": tool_id,
                    "content": result_text,
                })

            if not tool_results:
                # stop_reason was tool_use but only server-side tools fired (already
                # resolved inline). Loop another turn so the model can continue.
                continue

            messages.append({"role": "user", "content": tool_results})

        # max_iterations exhausted
        self.log(f"call_with_tools: max_iterations ({max_iterations}) reached", logging.WARNING)
        if not last_text:
            last_text = "[ERROR: max iterations reached without a final response]"
        return last_text, messages

    # ── compression helper ────────────────────────────────────────────
    def compress(self, text: str, max_tokens: int = 500) -> str:
        """If text is roughly over max_tokens, send to Haiku for summarization."""
        if not text:
            return text
        approx_tokens = len(text) // 4
        if approx_tokens <= max_tokens:
            return text

        compress_model = getattr(cfg.FIRM.models, "compress", HAIKU)
        compressor = BaseAgent(name=f"{self.name}::compress", model=compress_model,
                               max_output_tokens=max_tokens)
        sys_prompt = (
            "You are a precise compression assistant. Summarize the input "
            "into a structured note that preserves every concrete fact "
            f"(numbers, names, dates) but fits in roughly {max_tokens} tokens. "
            "No filler. No commentary. Output the summary directly."
        )
        result = compressor.call_claude(sys_prompt, text, max_tokens=max_tokens)
        if result.startswith("[ERROR"):
            self.log("compress: API failed, hard-truncating", logging.WARNING)
            return text[: max_tokens * 4] + "\n\n[TRUNCATED]"
        return result

    # ── session helpers ───────────────────────────────────────────────
    @classmethod
    def reset_session(cls) -> None:
        cls.session_cost = 0.0
        cls.call_log = []

    @classmethod
    def cost_summary(cls) -> str:
        if not cls.call_log:
            return "no API calls"
        by_agent: dict[str, float] = {}
        for c in cls.call_log:
            by_agent[c["agent"]] = by_agent.get(c["agent"], 0.0) + c["cost"]
        lines = [f"Total cost: ${cls.session_cost:.4f}",
                 f"Calls: {len(cls.call_log)}",
                 "By agent:"]
        for agent, c in sorted(by_agent.items(), key=lambda x: -x[1]):
            lines.append(f"  {agent:<28} ${c:.4f}")
        return "\n".join(lines)
