"""Optional small-model domain classifier (Admin role `classifier`, provider `classifier_llm`, <= 9B).

Used by domain_classify ONLY for units the rules left unclassified / ambiguous, and only when the provider is
configured and active (absent / inactive -> no calls at all). Output is constrained JSON
{labels, cues, abstain[, confidence]}; labels outside the taxonomy are dropped. A model confidence is kept only
when the model returns one and is always marked uncalibrated.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

from eidos.registry import get_prompt, get_provider

log = logging.getLogger(__name__)

PROMPT_KEY = "domain_classification"
MAX_MODEL_SIZE_B = 9.0
UNCALIBRATED_CUE = "model confidence is uncalibrated"

# Fallback schema when the prompt row carries none (the seed prompt has the same shape).
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "labels": {"type": "array", "items": {"type": "string"}},
        "cues": {"type": "array", "items": {"type": "string"}},
        "abstain": {"type": "boolean"},
        "confidence": {"type": "number"},
    },
    "required": ["labels", "cues", "abstain"],
}


@dataclass
class ModelOutcome:
    labels: list[str] = field(default_factory=list)
    cues: list[str] = field(default_factory=list)
    abstain: bool = True
    confidence: float | None = None
    provider_key: str | None = None
    model_name: str | None = None
    prompt_version: int | None = None


def classifier_provider(key: str | None):
    """The effective provider when usable, else None (missing, inactive, no endpoint, or declared > 9B)."""
    if not key:
        return None
    try:
        p = get_provider(key)
    except Exception as e:  # noqa: BLE001 - config problems mean "no classifier"
        log.warning("domain classifier provider %s unavailable: %s", key, e)
        return None
    if p is None or not getattr(p, "active", True) or not getattr(p, "base_url", None):
        return None
    size = (getattr(p, "params", None) or {}).get("model_size_b")
    try:
        if size is not None and float(size) > MAX_MODEL_SIZE_B:
            log.warning("domain classifier %s declares %sB > %sB; not used", key, size, MAX_MODEL_SIZE_B)
            return None
    except (TypeError, ValueError):
        pass
    return p


def make_client(provider):
    """Chat client for the provider (tests replace this with a fake)."""
    from eidos.providers import get_chat_client

    return get_chat_client(provider)


def _parse(res) -> dict:
    parsed = getattr(res, "parsed", None)
    if isinstance(parsed, dict):
        return parsed
    text = (getattr(res, "content", None) or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        out = json.loads(text)
    except ValueError:
        m = re.search(r"\{.*\}", text, re.DOTALL)
        out = json.loads(m.group(0)) if m else {}
    return out if isinstance(out, dict) else {}


class DomainClassifier:
    def __init__(self, provider, allowed_labels: list[str]):
        self.provider = provider
        self.client = make_client(provider)
        self.allowed = [d for d in allowed_labels if d != "unknown"]
        self.calls = 0

    def classify(self, unit_kind: str, title: str, context: str, text: str) -> ModelOutcome:
        """One model call. Raises on provider / parse failure (the caller keeps the rule result)."""
        p = get_prompt(PROMPT_KEY, {"unit_kind": unit_kind, "allowed_domains": ", ".join(self.allowed),
                                    "title": title or "", "context": context or "", "text": text or ""})
        if p is None:
            raise RuntimeError(f"prompt {PROMPT_KEY} not configured")
        self.calls += 1
        res = self.client.chat([{"role": "system", "content": p.system_prompt},
                                {"role": "user", "content": p.user_prompt}],
                               json_schema=p.output_schema or OUTPUT_SCHEMA, schema_name=PROMPT_KEY)
        data = _parse(res)
        labels = []
        for lab in data.get("labels") or []:
            lab = str(lab).strip().lower()
            if lab in self.allowed and lab not in labels:
                labels.append(lab)
        abstain = bool(data.get("abstain")) or not labels
        conf = data.get("confidence")
        try:
            conf = float(conf) if conf is not None and not isinstance(conf, bool) else None
        except (TypeError, ValueError):
            conf = None
        cues = [str(c)[:120] for c in (data.get("cues") or []) if str(c).strip()][:3]
        return ModelOutcome(labels=[] if abstain else sorted(labels), cues=cues, abstain=abstain,
                            confidence=None if abstain else conf,
                            provider_key=getattr(self.provider, "provider_key", None),
                            model_name=getattr(self.provider, "model_name", None) or getattr(res, "model", None),
                            prompt_version=p.version)
