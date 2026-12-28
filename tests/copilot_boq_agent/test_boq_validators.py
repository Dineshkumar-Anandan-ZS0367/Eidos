"""Agent E deterministic checks: identity, units, quantities, Indian-numbering words, amounts, contingency,
commercial gate, evidence ids (pure functions, no DB)."""

from __future__ import annotations

import pytest

from eidos.copilot.boq_agent import validators as v
from eidos.copilot.boq_agent.config import ELECTRICAL_SPEC_TOKENS
from eidos.copilot.boq_agent.config import VALIDATION_DEFAULTS as C
from eidos.copilot.planner import spec_tokens


@pytest.mark.parametrize("n,words", [
    (1, "Rupees One Only"),
    (19, "Rupees Nineteen Only"),
    (120000, "Rupees One Lakh Twenty Thousand Only"),
    (1050.75, "Rupees One Thousand Fifty and Seventy Five Paise Only"),
    (12345678.5, ("Rupees One Crore Twenty Three Lakh Forty Five Thousand Six Hundred Seventy Eight and Fifty Paise "
                 "Only")),
    (100000000, "Rupees Ten Crore Only"),
])
def test_indian_words_round_trip(n, words):
    assert v.indian_words(n) == words
    assert v.parse_words(words) == pytest.approx(n)


def test_parse_words_variants_and_rejections():
    assert v.parse_words("Rupees Two Lakhs Fifty-Five Thousand only") == 255000
    assert v.parse_words("Rs. Three Hundred and Five Only") == 305
    assert v.parse_words("Rs. 2,50,000/- only") is None          # figures are not words
    assert v.parse_words("Rupees banana Only") is None
    assert v.parse_words("") is None
    assert v.parse_words("One Hundred and Twenty Paise") == pytest.approx(100.20)
    assert v.parse_words("Five and One Hundred Twenty Paise") is None  # paise >= 100
    with pytest.raises(ValueError):
        v.indian_words(-1)


def test_words_check():
    ok = v.words_check("Rupees One Lakh Twenty Thousand Only", 120000, C)
    bad = v.words_check("Rupees One Lakh Only", 120000, C)
    assert ok["ok"] and not bad["ok"] and bad["severity"] == "error"


def test_amount_check_and_total():
    assert v.amount_check(10, 125.5, 1255, C)["ok"]
    assert v.amount_check(3, 33.333, 100.0, C)["ok"]               # rounding within tolerance
    assert not v.amount_check(10, 125.5, 1300, C)["ok"]
    assert not v.amount_check(None, 125.5, 1255, C)["ok"]
    assert v.total_amount(7, 12.345, C) == 86.42
    assert v.total_amount("x", 1, C) is None


def test_unit_check_weight_and_dimensions():
    assert v.unit_check("Weight", "kg", C)["ok"]
    assert v.unit_check(" Weight ", "t", C)["ok"]
    w = v.unit_check("Weight", None, C)
    assert not w["ok"] and "kg" in w["detail"]
    assert not v.unit_check("Weight", "m", C)["ok"]
    bad = v.unit_check("Nos.", "m", C)
    assert not bad["ok"] and bad["severity"] == "error"
    assert v.unit_check("Mtrs.", "m", C)["ok"]
    assert v.unit_check("Mtrs.", None, C)["ok"]


def test_qty_check():
    assert v.qty_check("12", "Nos.", C)["ok"]
    assert not v.qty_check("12.5", "Nos.", C)["ok"]               # a count is whole
    assert v.qty_check("12.5", "Mtrs.", C)["ok"]
    assert not v.qty_check(0, "m", C)["ok"]                        # absence is NOT_FOUND, never 0
    assert not v.qty_check("abc", "m", C)["ok"]


def test_contingency_check():
    assert v.contingency_check(5, "percent", C)["ok"]
    assert not v.contingency_check(150, "percent", C)["ok"]
    assert v.contingency_check(25000, "fixed", C)["ok"]
    assert not v.contingency_check(5, None, C)["ok"]               # never implied by the total


def test_commercial_gate_and_evidence_ids():
    assert not v.commercial_gate([])["ok"]
    assert not v.commercial_gate([{"evidence_id": "e1", "commercial_source": False}])["ok"]
    assert v.commercial_gate([{"evidence_id": "e1", "commercial_source": True}])["ok"]
    assert v.evidence_ids_check(["a"], {"a", "b"})["ok"]
    assert not v.evidence_ids_check(["c"], {"a"})["ok"]
    assert not v.evidence_ids_check([], {"a"})["ok"]


def test_identity_rejects_sibling_cable():
    toks = spec_tokens("1C X 630 sq.mm., 33 kV (E), A2XFY", ELECTRICAL_SPEC_TOKENS)
    assert "1C X 630 SQ.MM" in toks and "33 KV" in toks
    words = ["XLPE", "CABLE"]
    st, d = v.identity("Cable schedule: 3C X 240 SQ.MM 6.6 kV A2XFY XLPE cable 450 m", words, toks,
                       ELECTRICAL_SPEC_TOKENS)
    assert st == "wrong_item" and d["conflicts"]
    assert v.identity("1C x 630 sq.mm 33 kV A2XFY XLPE cable, 1200 m", words, toks, ELECTRICAL_SPEC_TOKENS)[0] \
        == "names_item"
    assert v.identity("XLPE cable laid in trench", words, toks, ELECTRICAL_SPEC_TOKENS)[0] == "partial"
    assert v.identity("transformer foundation", words, toks, ELECTRICAL_SPEC_TOKENS)[0] == "unrelated"


def test_identity_check_over_bundle():
    assert not v.identity_check([{"evidence_id": "a", "validation_status": "wrong_item"}])["ok"]
    w = v.identity_check([{"evidence_id": "a", "validation_status": "unrelated"}])
    assert not w["ok"] and w["severity"] == "warning"
    assert v.identity_check([{"evidence_id": "a", "validation_status": "names_item"}])["severity"] == "info"
    assert v.errors([{"ok": False, "severity": "error"}, {"ok": False, "severity": "warning"}]) == \
        [{"ok": False, "severity": "error"}]


def test_voltage_grade_separates_sibling_cables():
    assert v.voltages("650 / 1100 V grade") == {650.0, 1100.0}
    assert v.voltages("1C X 630 sq.mm., 33 kV (E)") == {33000.0}
    assert v.voltages("33000 Volts") == {33000.0} and v.voltages("M20x1.5 gland") == set()
    toks = spec_tokens("3C x 240 Sq.mm. , A2XFY", ELECTRICAL_SPEC_TOKENS)
    mv = "MV cable schedule: 3C X 240 sq.mm 6.6 kV A2XFY XLPE cable, 800 m"
    lv = "LV cable schedule: 3C X 240 sq.mm 1.1 kV A2XFY cable, 450 m"
    st, d = v.identity(mv, ["CABLE"], toks, ELECTRICAL_SPEC_TOKENS, row_voltages={650.0, 1100.0})
    assert st == "wrong_item" and d["conflicts"][-1]["kind"] == "voltage"
    assert v.identity(lv, ["CABLE"], toks, ELECTRICAL_SPEC_TOKENS, row_voltages={650.0, 1100.0})[0] == "names_item"
    assert v.identity(mv, ["CABLE"], toks, ELECTRICAL_SPEC_TOKENS)[0] == "names_item"  # no grade known: no veto


def test_json_call_retries_a_reply_without_json():
    from types import SimpleNamespace

    from eidos.copilot.boq_agent.runtime import json_call

    class Client:
        def __init__(self, replies):
            self.replies, self.calls = list(replies), []

        def chat(self, messages, **kw):
            self.calls.append((messages, kw))
            content, finish = self.replies.pop(0)
            return SimpleNamespace(content=content, parsed=None, model="m", latency_s=0.1,
                                   raw={"choices": [{"finish_reason": finish}]})

    c = Client([("Let me think about the scope...", "length"), ('{"fields": []}', "stop")])
    parsed, info = json_call(c, "sys", "user", {"type": "object"}, max_tokens=500)
    assert parsed == {"fields": []} and info["retried"] == 1 and "error" not in info
    assert c.calls[1][1]["max_tokens"] == 1000                    # cut reply: twice the limit
    assert "ONLY the JSON object" in c.calls[1][0][-1]["content"]
    c = Client([("no json", "stop"), ("still none", "stop")])
    parsed, info = json_call(c, "sys", "user", {"type": "object"})
    assert parsed is None and info["error"] == "no JSON object in the reply" and len(c.calls) == 2
    c = Client([("no json", "stop")])
    assert json_call(c, "s", "u", {}, retries=0)[0] is None and len(c.calls) == 1
