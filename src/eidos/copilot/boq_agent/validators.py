"""Agent E (deterministic part) - field validation outside the model. Every check returns
{check, ok, severity (error | warning | info), detail}; an error check makes the field unusable as accepted.

    identity(text, item_words, spec_tokens, patterns)      does this evidence name the row's own item?
    unit_check(row_unit, value_unit, vcfg)                 the value's unit fits the row's unit ("Weight" -> kg/t)
    qty_check(value, unit, vcfg)                           whole numbers for count units, positive, finite
    indian_words(n) / parse_words(text) / words_check      "Rupees One Lakh Twenty Thousand Only" <-> 120000
    amount_check(qty, rate, amount, vcfg)                  total = qty x rate (tolerance, rounding)
    contingency_check(value, basis)                        percent | fixed | other; never implied by the total
    commercial_gate(evidence)                              commercial values only from approved commercial sources
    evidence_ids_check(ids, bundle)                        every cited id exists in the row's bundle
    validate_field(...)                                    the checks that apply to one FieldResult
"""

from __future__ import annotations

import math
import re
from typing import Any

# ---------------------------------------------------------------------------------------------- identity


def _norm_text(text: str) -> str:
    return " ".join(str(text or "").upper().replace("×", "X").replace("²", "2").split())


def _loose(tok: str) -> str:
    return re.sub(r"[^A-Z0-9.]", "", str(tok or "").upper().replace("×", "X")).rstrip(".")


_VOLT_PAIR = re.compile(r"(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*(kV|V|volts?)\b", re.IGNORECASE)
_VOLT = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(kV|V|volts?)\b", re.IGNORECASE)


def voltages(text: str) -> set[float]:
    """Voltages printed in a text, in volts ("33 kV" -> 33000, "650 / 1100 V" -> 650 and 1100)."""
    out: set[float] = set()
    t = str(text or "")
    for m in _VOLT_PAIR.finditer(t):
        f = 1000.0 if m.group(3).lower() == "kv" else 1.0
        out.update({float(m.group(1)) * f, float(m.group(2)) * f})
    for m in _VOLT.finditer(_VOLT_PAIR.sub(" ", t)):
        f = 1000.0 if m.group(2).lower() == "kv" else 1.0
        out.add(float(m.group(1)) * f)
    return {v for v in out if v > 0}


def identity(text: str, item_words: list[str], spec_tokens: list[str], patterns: list[str] | None = None, *,
             label: str | None = None, min_subject_hits: int = 1,
             row_voltages: set[float] | None = None) -> tuple[str, dict]:
    """(names_item | partial | wrong_item | unrelated, detail). wrong_item: the text prints a token of the same
    kind as one of the row's (same spec pattern) with another value and never the row's own (e.g. 3C X 240 SQ.MM
    for a 1C X 630 SQ.MM row) - evidence of a sibling item that must never be transferred."""
    from eidos.copilot.planner import spec_regex

    up = _norm_text(text)
    words = [w.upper() for w in item_words or [] if len(w) >= 3]
    hits = [w for w in words if re.search(rf"(?<![A-Z0-9]){re.escape(w)}", up)]
    found = [t for t in spec_tokens or [] if spec_regex(t) and re.search(spec_regex(t), up, re.IGNORECASE)]
    missing = [t for t in spec_tokens or [] if t not in found]
    conflicts: list[dict] = []
    for p in patterns or []:
        try:
            rx = re.compile(p, re.IGNORECASE)
        except re.error:
            continue
        mine = [t for t in spec_tokens or [] if rx.fullmatch(t) or rx.search(t)]
        if not mine or any(t in found for t in mine):
            continue
        theirs = {" ".join(m.group(0).split()) for m in rx.finditer(up)}
        theirs = {t for t in theirs if _loose(t) not in {_loose(x) for x in mine}}
        if theirs:
            conflicts.append({"row": mine, "evidence": sorted(theirs)[:3]})
    lab = bool(label) and _loose(label) and _loose(label) in re.sub(r"[^A-Z0-9.]", "", up)
    detail = {"item_hits": hits, "spec_found": found, "spec_missing": missing, "conflicts": conflicts,
              "label": bool(lab)}
    if row_voltages:  # the row's voltage grade (own text or its parent: "650 / 1100 V" LV cables)
        ev_v = voltages(text)
        if ev_v and not any(abs(a - b) <= 0.01 * max(a, b) for a in ev_v for b in row_voltages):
            detail["conflicts"] = conflicts = [*conflicts, {"row": sorted(row_voltages), "evidence": sorted(ev_v),
                                                            "kind": "voltage"}]
            return "wrong_item", detail
    if conflicts and (not found or len(conflicts) >= len(missing) > 0):
        return "wrong_item", detail
    enough = len(hits) >= min_subject_hits or not words or lab
    if enough and not missing:
        return "names_item", detail
    if enough or (found and not missing):
        return "partial", detail
    return "unrelated", detail


# ---------------------------------------------------------------------------------------------- units / qty
def _unit(raw: str | None) -> tuple[str | None, str | None]:
    from eidos.copilot import units

    if not raw:
        return None, None
    try:
        return units.normalize_unit(str(raw))
    except Exception:  # noqa: BLE001
        return None, None


def unit_check(row_unit: str | None, value_unit: str | None, vcfg: dict) -> dict:
    amb = {str(k).lower(): [str(u).lower() for u in v] for k, v in (vcfg.get("ambiguous_units") or {}).items()}
    ru = str(row_unit or "").strip().rstrip(".").lower()
    if ru in amb:  # "Weight": a quantity name, not a unit - the evidence must say kg or t
        vu, _ = _unit(value_unit)
        ok = bool(vu) and str(vu).lower() in amb[ru]
        return {"check": "unit", "ok": ok, "severity": "error" if not ok else "info",
                "detail": f"row unit '{row_unit}' names a quantity; the evidence must state one of {amb[ru]}"
                          + (f" (got {value_unit})" if value_unit else " (no unit stated)")}
    rc, rd = _unit(row_unit)
    vc, vd = _unit(value_unit)
    if not value_unit or not row_unit:
        return {"check": "unit", "ok": True, "severity": "info", "detail": "unit taken from the row"}
    if rd and vd and rd != vd:
        return {"check": "unit", "ok": False, "severity": "error",
                "detail": f"value unit {value_unit} ({vd}) does not fit row unit {row_unit} ({rd})"}
    if rc and vc and rc != vc:
        return {"check": "unit", "ok": True, "severity": "warning",
                "detail": f"value in {value_unit}, row in {row_unit}: converted"}
    return {"check": "unit", "ok": True, "severity": "info", "detail": "unit consistent"}


def qty_check(value: Any, unit: str | None, vcfg: dict) -> dict:
    from eidos.copilot.calc import parse_number

    n = parse_number(value)
    if n is None or math.isnan(n) or math.isinf(n):
        return {"check": "qty", "ok": False, "severity": "error", "detail": f"not a number: {value!r}"}
    if n <= 0:
        return {"check": "qty", "ok": False, "severity": "error", "detail": "a quantity is positive (absence is "
                                                                             "NOT_FOUND, never 0)"}
    _code, dim = _unit(unit)
    if dim in set(vcfg.get("count_dimensions") or ["count"]) and abs(n - round(n)) > 1e-9:
        return {"check": "qty", "ok": False, "severity": "error", "detail": f"{n} {unit}: a count is whole"}
    return {"check": "qty", "ok": True, "severity": "info", "detail": f"{n:g}"}


# ---------------------------------------------------------------------------------------------- words <-> number
_ONES = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve",
         "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen"]
_TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]


def _below_100(n: int) -> str:
    if n < 20:
        return _ONES[n]
    return (_TENS[n // 10] + (" " + _ONES[n % 10] if n % 10 else "")).strip()


def _below_1000(n: int) -> str:
    h, r = divmod(n, 100)
    parts = []
    if h:
        parts.append(f"{_ONES[h]} Hundred")
    if r:
        parts.append(_below_100(r))
    return " ".join(parts)


def indian_words(amount: float, *, currency: str = "Rupees", subunit: str = "Paise", suffix: str = "Only") -> str:
    """Indian numbering in words: 12345678.5 -> "Rupees One Crore Twenty Three Lakh Forty Five Thousand Six Hundred
    Seventy Eight and Fifty Paise Only"."""
    if amount is None or amount < 0 or math.isnan(amount):
        raise ValueError(f"cannot write {amount!r} in words")
    rupees = math.floor(amount + 1e-9)
    paise = round((amount - rupees) * 100)
    if paise == 100:
        rupees, paise = rupees + 1, 0
    parts: list[str] = []
    crore, rest = divmod(rupees, 10_000_000)
    lakh, rest = divmod(rest, 100_000)
    thousand, rest = divmod(rest, 1000)
    if crore:
        parts.append(f"{_below_1000(crore) if crore < 1000 else indian_words(crore, currency='', subunit='', suffix='').strip()} Crore")
    if lakh:
        parts.append(f"{_below_100(lakh)} Lakh")
    if thousand:
        parts.append(f"{_below_100(thousand)} Thousand")
    if rest:
        parts.append(_below_1000(rest))
    text = " ".join(p for p in parts if p).strip() or "Zero"
    if paise:
        text += f" and {_below_100(paise)} {subunit}".rstrip()
    return " ".join(x for x in (currency, text, suffix) if x).strip()


_WORD_VALUES = {w.lower(): i for i, w in enumerate(_ONES) if w}
_WORD_VALUES.update({w.lower(): i * 10 for i, w in enumerate(_TENS) if w})
_WORD_VALUES["zero"] = 0
_SCALES = {"hundred": 100, "thousand": 1_000, "lakh": 100_000, "lakhs": 100_000, "lac": 100_000, "lacs": 100_000,
           "crore": 10_000_000, "crores": 10_000_000, "million": 1_000_000, "billion": 1_000_000_000}


def _words_to_int(words: list[str]) -> int | None:
    total, current, seen = 0, 0, False
    for w in words:
        if w in _WORD_VALUES:
            current += _WORD_VALUES[w]
            seen = True
        elif w == "hundred":
            current = max(current, 1) * 100
            seen = True
        elif w in _SCALES:
            total += max(current, 1) * _SCALES[w]
            current = 0
            seen = True
        elif w in ("and", "only", "rupees", "rupee", "rs", "inr", "-"):
            continue
        else:
            return None
    return total + current if seen else None


def parse_words(text: str) -> float | None:
    """Amount in words -> number (Indian and international scales, "and ... Paise"); None when not parseable."""
    if re.search(r"\d", str(text or "")):  # figures are not words: the words column must spell the amount
        return None
    t = re.sub(r"[^a-z ]", " ", str(text or "").lower().replace("-", " "))
    t = re.sub(r"\b(rs|inr|rupees?|only)\b", " ", t)
    words = t.split()
    if not words:
        return None
    paise = 0
    for marker in ("paise", "paisa", "ps"):
        if marker in words:
            i = words.index(marker)
            j = max((k for k in range(i) if words[k] == "and"), default=None)
            if j is None:
                return None
            p = _words_to_int(words[j + 1: i])
            if p is None or p >= 100:
                return None
            paise, words = p, words[:j]
            break
    rupees = _words_to_int(words)
    if rupees is None:
        return None
    return rupees + paise / 100.0


def words_check(words: str | None, number: Any, vcfg: dict) -> dict:
    from eidos.copilot.calc import parse_number

    n = parse_number(number)
    w = parse_words(words or "")
    tol = float((vcfg.get("words") or {}).get("tolerance") or 0.005)
    if n is None or w is None:
        return {"check": "words", "ok": False, "severity": "error",
                "detail": f"cannot compare words {words!r} with {number!r}"}
    ok = abs(w - n) <= tol
    return {"check": "words", "ok": ok, "severity": "info" if ok else "error",
            "detail": f"words = {w:g}, number = {n:g}"}


# ---------------------------------------------------------------------------------------------- amounts
def amount_check(qty: Any, rate: Any, amount: Any, vcfg: dict) -> dict:
    from eidos.copilot.calc import parse_number

    q, r, a = parse_number(qty), parse_number(rate), parse_number(amount)
    if None in (q, r, a):
        return {"check": "amount", "ok": False, "severity": "error",
                "detail": f"needs qty, rate and amount (got {qty!r}, {rate!r}, {amount!r})"}
    acfg = vcfg.get("amount") or {}
    expected = round(q * r, int(acfg.get("decimals") or 2))
    tol = max(float(acfg.get("abs_tolerance") or 0.5), abs(expected) * float(acfg.get("rel_tolerance") or 0))
    ok = abs(a - expected) <= tol
    return {"check": "amount", "ok": ok, "severity": "info" if ok else "error",
            "detail": f"{q:g} x {r:g} = {expected:,.2f}; amount {a:,.2f}"}


def total_amount(qty: Any, rate: Any, vcfg: dict) -> float | None:
    from eidos.copilot.calc import parse_number

    q, r = parse_number(qty), parse_number(rate)
    if q is None or r is None:
        return None
    return round(q * r, int((vcfg.get("amount") or {}).get("decimals") or 2))


def contingency_check(value: Any, basis: str | None, vcfg: dict) -> dict:
    bases = [str(b) for b in (vcfg.get("contingency") or {}).get("bases") or ["percent", "fixed", "other"]]
    if basis not in bases:
        return {"check": "contingency", "ok": False, "severity": "error",
                "detail": f"contingency basis must be one of {bases} (got {basis!r}); it is never implied by the "
                          "total amount"}
    if basis == "percent":
        from eidos.copilot.calc import parse_number

        n = parse_number(value)
        if n is None or not 0 <= n <= 100:
            return {"check": "contingency", "ok": False, "severity": "error", "detail": f"percent {value!r}"}
    return {"check": "contingency", "ok": True, "severity": "info", "detail": f"basis {basis}"}


# ---------------------------------------------------------------------------------------------- provenance
def commercial_gate(evidence: list[dict]) -> dict:
    bad = [e.get("evidence_id") for e in evidence if not e.get("commercial_source")]
    if not evidence:
        return {"check": "commercial_source", "ok": False, "severity": "error",
                "detail": "no evidence from an approved commercial source"}
    return {"check": "commercial_source", "ok": not bad, "severity": "error" if bad else "info",
            "detail": "all evidence from approved commercial sources" if not bad else
            f"evidence {bad[:5]} is not from an approved commercial source (prices are never taken from technical "
            "documents)"}


def evidence_ids_check(ids: list[str], bundle_ids: set[str]) -> dict:
    unknown = [i for i in ids or [] if i not in bundle_ids]
    if not ids:
        return {"check": "evidence_ids", "ok": False, "severity": "error", "detail": "no evidence cited"}
    return {"check": "evidence_ids", "ok": not unknown, "severity": "error" if unknown else "info",
            "detail": "every cited evidence is in the bundle" if not unknown else f"unknown evidence {unknown[:5]}"}


def identity_check(evidence: list[dict]) -> dict:
    """The cited evidence names the row's item (bundle validation_status); a sibling's evidence is an error."""
    wrong = [e.get("evidence_id") for e in evidence if e.get("validation_status") == "wrong_item"]
    named = [e for e in evidence if e.get("validation_status") in ("names_item", "partial")]
    if wrong:
        return {"check": "identity", "ok": False, "severity": "error",
                "detail": f"evidence {wrong[:5]} is about another item (different size / rating / type)"}
    if not named:
        return {"check": "identity", "ok": False, "severity": "warning",
                "detail": "no cited evidence names this row's item"}
    full = any(e.get("validation_status") == "names_item" for e in named)
    return {"check": "identity", "ok": True, "severity": "info" if full else "warning",
            "detail": "the evidence names the item" + ("" if full else " (without its size / rating tokens)")}


def validate_field(fr: dict, row, bundle_by_id: dict[str, dict], results: dict[str, dict], vcfg: dict) -> list[dict]:
    """The deterministic checks of one FieldResult (dict) against the row, its bundle and the row's other fields."""
    from eidos.copilot.calc import parse_number

    status = fr.get("status")
    if status in ("NOT_FOUND", "NOT_APPLICABLE"):
        return []
    field = fr.get("field_name")
    ids = list(fr.get("evidence_ids") or [])
    cited = [bundle_by_id[i] for i in ids if i in bundle_by_id]
    checks = [evidence_ids_check(ids, set(bundle_by_id))]
    if status in ("FOUND", "AMBIGUOUS", "CONFLICTING", "NEEDS_REVIEW") and cited:
        checks.append(identity_check(cited))
    value = fr.get("normalized_value") if fr.get("normalized_value") is not None else fr.get("value")
    if value is None:
        return checks
    other = {k: (v.get("normalized_value") if v.get("normalized_value") is not None else v.get("value"))
             for k, v in results.items() if v.get("status") in ("FOUND", "CALCULATED")}
    if field == "qty":
        checks.append(unit_check(row.unit_raw, fr.get("unit"), vcfg))
        checks.append(qty_check(value, fr.get("unit") or row.unit_raw, vcfg))
    elif field in ("unit_rate", "total_amount", "contingency", "unit_rate_words"):
        if status == "FOUND" and (vcfg.get("commercial") or {}).get("require_commercial_source", True):
            checks.append(commercial_gate(cited))
        if field in ("unit_rate", "total_amount") and parse_number(value) is None:
            checks.append({"check": "number", "ok": False, "severity": "error", "detail": f"not a number: {value!r}"})
        if field == "unit_rate_words" and other.get("unit_rate") is not None:
            checks.append(words_check(str(value), other["unit_rate"], vcfg))
        if field == "total_amount" and other.get("qty") is not None and other.get("unit_rate") is not None:
            checks.append(amount_check(other["qty"], other["unit_rate"], value, vcfg))
        if field == "contingency":
            checks.append(contingency_check(value, (fr.get("calculation_details") or {}).get("basis"), vcfg))
    elif field in ("scope_of_supply", "remarks"):
        mx = int((vcfg.get("text_fields") or {}).get("max_chars") or 600)
        if len(str(value)) > mx:
            checks.append({"check": "length", "ok": False, "severity": "warning", "detail": f"> {mx} characters"})
    return checks


def errors(checks: list[dict]) -> list[dict]:
    return [c for c in checks if not c.get("ok") and c.get("severity") == "error"]


__all__ = [
    "amount_check",
    "commercial_gate",
    "contingency_check",
    "errors",
    "evidence_ids_check",
    "identity",
    "identity_check",
    "indian_words",
    "parse_words",
    "qty_check",
    "total_amount",
    "unit_check",
    "validate_field",
    "voltages",
    "words_check",
]
