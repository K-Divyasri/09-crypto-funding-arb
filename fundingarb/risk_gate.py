"""The risk gate — the thing that keeps a fat funding rate from eating you.

The carry trade's quiet killer isn't a bad funding number; it's the event that
makes the spread *stop converging*. A stablecoin depeg, an exchange insolvency,
a bridge hack, a token the perp is written on getting exploited — when that
happens the "30% APR" you were collecting is dwarfed by the leg that just blew
up. Funding looks best right before it breaks.

So before sizing a trade we scan the recent news/social chatter for that class
of risk and answer one question: is it **safe**, **elevated**, or **danger**?
A ``danger`` verdict vetoes the trade no matter how rich the carry.

Two backends, one interface (same pattern as the rest of the repo):

  * **LLM gate** (when ``ANTHROPIC_API_KEY`` is set): Claude reads the headlines
    and returns a schema-validated verdict with cited evidence — every veto is
    auditable.
  * **Heuristic gate** (default, offline, free, deterministic): a transparent
    keyword scan over the same headlines. No key, no network — which is what
    keeps the demo free-tier-hostable and the smoke test reproducible.

Verdicts are cached by their headline set so the slow path runs once per news
event, never twice on the fast signal path for the same input.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

# Phrases that mark the kind of break that strands a carry trade. Conservative
# on purpose: these are events you do not want to be holding a levered short
# perp into.
_DANGER_KEYWORDS = (
    "depeg",
    "de-peg",
    "lost its peg",
    "exploit",
    "hack",
    "drained",
    "insolven",
    "bankruptc",
    "halt withdrawal",
    "withdrawals paused",
    "withdrawals frozen",
    "rug",
    "exit scam",
    "delist",
    "liquidation cascade",
    "bridge attack",
)

# Softer signals — not an automatic veto, but they raise the risk level.
_ELEVATED_KEYWORDS = (
    "investigation",
    "probe",
    "lawsuit",
    "subpoena",
    "outflow",
    "fud",
    "concerns over",
    "scrutiny",
    "downtime",
    "degraded",
)

MODEL = "claude-opus-4-8"


@dataclass
class RiskVerdict:
    """The gate's answer for one candidate trade.

    ``risk_level`` is ``"safe"`` / ``"elevated"`` / ``"danger"``; ``confidence``
    is in [0, 1]; ``evidence`` quotes the headlines that drove it; ``source``
    records which backend decided.
    """

    risk_level: str = "safe"
    confidence: float = 0.0
    evidence: list = field(default_factory=list)
    source: str = "none"

    @property
    def veto(self) -> bool:
        """True when the trade should be blocked (danger held with conviction)."""
        return self.risk_level == "danger" and self.confidence >= 0.5


class HeuristicGate:
    """Keyword-based risk classifier — no API key, no network, deterministic."""

    source = "heuristic"

    def classify(self, headlines: list) -> RiskVerdict:
        if not headlines:
            return RiskVerdict(source=self.source)

        danger = [h for h in headlines
                  if any(kw in h.lower() for kw in _DANGER_KEYWORDS)]
        if danger:
            confidence = min(0.6 + 0.15 * (len(danger) - 1), 0.95)
            return RiskVerdict("danger", confidence, danger, self.source)

        elevated = [h for h in headlines
                    if any(kw in h.lower() for kw in _ELEVATED_KEYWORDS)]
        if elevated:
            return RiskVerdict("elevated", 0.55, elevated, self.source)

        return RiskVerdict("safe", 0.6, [], self.source)


class LLMGate:
    """Anthropic-backed risk classifier with schema-validated output.

    Falls back to ``elevated`` (caution, but not a hard veto) on any API error so
    a transient failure neither invents a veto nor silently waves a trade through.
    """

    source = "llm"

    def __init__(self, model: str = MODEL):
        import anthropic  # lazy: the heuristic path needs no SDK

        self.model = model
        self.client = anthropic.Anthropic()

    def classify(self, headlines: list) -> RiskVerdict:
        if not headlines:
            return RiskVerdict(source=self.source)

        from pydantic import BaseModel, Field

        class _Verdict(BaseModel):
            risk_level: str = Field(description="'safe', 'elevated', or 'danger'")
            confidence: float = Field(description="0.0-1.0 confidence in the call")
            evidence: list[str] = Field(description="headlines that justify it")

        joined = "\n".join(f"- {h}" for h in headlines)
        prompt = (
            "You are a risk gate for a crypto funding-rate carry trade (long "
            "spot / short perpetual, or the reverse). The trade collects funding "
            "but is destroyed by events that break spot<->perp convergence: a "
            "stablecoin depeg, an exchange insolvency or withdrawal halt, a "
            "protocol/bridge exploit, or a forced liquidation cascade. Read the "
            "recent headlines and judge the risk of such an event to this trade "
            "right now.\n\n"
            f"Recent headlines:\n{joined}\n\n"
            "Return 'danger' only for a concrete, imminent threat to peg, "
            "solvency, or convergence; 'elevated' for softer warning signs; "
            "'safe' otherwise. Cite the headlines behind your call."
        )

        try:
            resp = self.client.messages.parse(
                model=self.model,
                max_tokens=1024,
                messages=[{"role": "user", "content": prompt}],
                output_format=_Verdict,
            )
            v = resp.parsed_output
            level = v.risk_level.lower().strip()
            if level not in {"safe", "elevated", "danger"}:
                level = "elevated"
            conf = float(min(max(v.confidence, 0.0), 1.0))
            return RiskVerdict(level, conf, list(v.evidence), self.source)
        except Exception:  # noqa: BLE001 - never let an API hiccup halt the desk
            return RiskVerdict("elevated", 0.0, [], self.source)


class CachingGate:
    """Wraps a backend and memoizes verdicts by their (sorted) headline set."""

    def __init__(self, backend):
        self.backend = backend
        self.source = backend.source
        self._cache: dict = {}

    def classify(self, headlines: list) -> RiskVerdict:
        key = tuple(sorted(headlines))
        if key not in self._cache:
            self._cache[key] = self.backend.classify(list(headlines))
        return self._cache[key]


def make_gate(mode: str = "auto"):
    """Build a gate. ``mode`` is ``"auto"`` / ``"llm"`` / ``"heuristic"``.

    ``auto`` uses the LLM when ``ANTHROPIC_API_KEY`` is set and the SDK imports
    cleanly, otherwise the heuristic. Returns a caching wrapper either way.
    """
    if mode == "heuristic":
        return CachingGate(HeuristicGate())

    if mode == "llm" or (mode == "auto" and os.getenv("ANTHROPIC_API_KEY")):
        try:
            return CachingGate(LLMGate())
        except Exception:  # noqa: BLE001 - SDK missing or client init failed
            if mode == "llm":
                raise
    return CachingGate(HeuristicGate())
