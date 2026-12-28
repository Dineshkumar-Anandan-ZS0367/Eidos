"""Unit registry (ruleset `copilot_units`): raw unit text -> (normalized code, dimension), and conversions.

    normalize_unit("Cub.m")  -> ("m3", "volume")
    normalize_unit("Mtrs.")  -> ("m", "length")
    normalize_unit("Date : 02-09-2023") -> (None, None)
    convert(2.5, "MT", "kg") -> 2500.0          convert(1, "MT", "Nos") -> raises UnitError (never across dimensions)

Matching is on a canonical key: lower case, whitespace collapsed, trailing dots dropped; a second key also drops
inner dots and spaces ("Sq. m." == "sqm"). Codes and dimensions come from the DB ruleset (seed YAML fallback).

Dimension algebra (eidos.copilot.compute): every unit also has base-dimension exponents - its own `dims` in the
ruleset, else the `dimension_exponents` block of the ruleset for its dimension name (count / ratio are
dimensionless {}): `si(raw)` -> (factor to coherent SI, exponents, code), e.g. si("kg/m3") -> (1.0, {M:1, L:-3}).
Compound spellings that are not registered ("t/m^3", "kg*m", "mm2") are composed from registered parts.

Typed attributes: `typed_attributes(attrs)` turns the approved schema's attribute columns (raw text, e.g.
size_inch "1 1/2", rating "150#") into {value, unit, kind, raw} by the ruleset `copilot_attribute_types`.
"""

from __future__ import annotations

import re

from eidos.copilot.workbook import load_rules


class UnitError(ValueError):
    """Conversion across dimensions or between unknown units."""


def _key(raw: str) -> str:
    s = re.sub(r"\s+", " ", str(raw).strip().lower())
    return s.rstrip(".").strip()


def _key2(raw: str) -> str:
    return re.sub(r"[\s.]", "", _key(raw))


# Identical to the `dimension_exponents` block of ruleset copilot_units (config/seed/copilot/workbook.yaml, v2):
# base dimensions L (length), M (mass), T (time); counts and ratios are dimensionless.
DIMENSION_EXPONENTS: dict[str, dict[str, float]] = {
    "length": {"L": 1}, "area": {"L": 2}, "volume": {"L": 3}, "mass": {"M": 1}, "count": {}, "ratio": {},
    "dimensionless": {}, "density": {"M": 1, "L": -3}, "linear_mass": {"M": 1, "L": -1},
    "areal_mass": {"M": 1, "L": -2}, "time": {"T": 1},
}


def _dims(d) -> dict[str, float] | None:
    if not isinstance(d, dict):
        return None
    out = {}
    for k, v in d.items():
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None
        if f:
            out[str(k)] = f
    return out


def registry() -> dict:
    """{"by_key": {canonical spelling: entry}, "by_code": {code: entry}, "dimensions": {name: exponents}} built
    from the ruleset."""
    by_key: dict[str, dict] = {}
    by_code: dict[str, dict] = {}
    rules = load_rules("copilot_units")
    dimensions = {k: dict(v) for k, v in DIMENSION_EXPONENTS.items()}
    for e in rules:
        if isinstance(e, dict) and e.get("id") == "dimension_exponents" and isinstance(e.get("dimensions"), dict):
            for name, d in e["dimensions"].items():
                dd = _dims(d)
                if dd is not None:
                    dimensions[str(name)] = dd
    for e in rules:
        if not isinstance(e, dict) or not e.get("code"):
            continue
        entry = {"code": str(e["code"]), "dimension": e.get("dimension"), "factor": float(e.get("factor") or 1)}
        own = _dims(e.get("dims")) if e.get("dims") is not None else None
        entry["dims"] = own if own is not None else dimensions.get(str(e.get("dimension")))
        by_code[entry["code"].lower()] = entry
        for spelling in [e["code"], *(e.get("aliases") or [])]:
            for k in (_key(str(spelling)), _key2(str(spelling))):
                if k:
                    by_key.setdefault(k, entry)
    return {"by_key": by_key, "by_code": by_code, "dimensions": dimensions}


def lookup(raw) -> dict | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s or len(s) > 40:
        return None
    reg = registry()
    for k in (_key(s), _key2(s)):
        if k in reg["by_key"]:
            return reg["by_key"][k]
    # "Nos. (each)" / "MT (approx)" -> leading token
    m = re.match(r"^([A-Za-z.²³]+(?:\s?[A-Za-z.²³]+)?)\s*\(", s)
    if m:
        for k in (_key(m.group(1)), _key2(m.group(1))):
            if k in reg["by_key"]:
                return reg["by_key"][k]
    return None


def normalize_unit(raw) -> tuple[str | None, str | None]:
    """(normalized code, dimension); (None, None) when the text is not a known unit."""
    e = lookup(raw)
    return (e["code"], e["dimension"]) if e else (None, None)


def is_unit(raw) -> bool:
    return lookup(raw) is not None


def unit_in_text(text: str | None) -> tuple[str | None, str | None]:
    """A unit named inside a header such as "WEIGHT(kg)" or "Wt in kg" -> ("kg", "mass")."""
    if not text:
        return None, None
    for m in re.finditer(r"\(([^()]{1,12})\)", text):
        n = normalize_unit(m.group(1))
        if n[0]:
            return n
    m = re.search(r"\bin\s+([A-Za-z.²³]{1,8})\s*$", text.strip(), re.IGNORECASE)
    if m:
        n = normalize_unit(m.group(1))
        if n[0]:
            return n
    return None, None


def convert(value: float, from_unit: str, to_unit: str) -> float:
    """Convert between units of the same dimension. Raises UnitError for unknown units or different dimensions."""
    a, b = lookup(from_unit), lookup(to_unit)
    if a is None or b is None:
        raise UnitError(f"unknown unit: {from_unit if a is None else to_unit!r}")
    if a["dimension"] != b["dimension"]:
        raise UnitError(f"cannot convert {a['code']} ({a['dimension']}) to {b['code']} ({b['dimension']})")
    return float(value) * a["factor"] / b["factor"]


# ---------------------------------------------------------------------------------------------- SI / dimensions
_DIMENSIONLESS = {"", "-", "1", "none", "dimensionless", "unitless"}
_POW = re.compile(r"^(?P<base>[^/*·]+?)\s*(?:\^\s*(?P<e1>-?\d+)|(?P<e2>[23²³]))$")


def _factor_dims(token: str) -> tuple[float, dict[str, float], str]:
    e = lookup(token)
    if e is not None:
        if e.get("dims") is None:
            raise UnitError(f"unit {e['code']} ({e.get('dimension')}) has no dimension exponents")
        return float(e["factor"]), dict(e["dims"]), e["code"]
    m = _POW.match(token.strip())
    if m:
        exp = int(m.group("e1")) if m.group("e1") else {"2": 2, "3": 3, "²": 2, "³": 3}[m.group("e2")]
        f, d, code = _factor_dims(m.group("base"))
        return f ** exp, {k: v * exp for k, v in d.items()}, f"{code}^{exp}"
    raise UnitError(f"unknown unit: {token!r}")


def si(raw) -> tuple[float, dict[str, float], str]:
    """(factor to coherent SI, base-dimension exponents, code) of a unit; blank / "1" = dimensionless.
    Registered spellings first, then a composition of registered parts ("t/m^3", "kg*m", "mm2").
    Raises UnitError for an unknown unit or one without exponents (never guessed)."""
    s = "" if raw is None else str(raw).strip()
    if s.lower() in _DIMENSIONLESS:
        return 1.0, {}, "1"
    try:
        return _factor_dims(s)
    except UnitError:
        if not re.search(r"[/*·]", s):
            raise
    parts = [p.strip() for p in s.split("/")]
    if any(not p for p in parts):
        raise UnitError(f"unknown unit: {s!r}")
    factor, dims, codes = 1.0, {}, []
    for i, part in enumerate(parts):
        for tok in (t.strip() for t in re.split(r"[*·]", part)):
            if not tok:
                raise UnitError(f"unknown unit: {s!r}")
            f, d, code = _factor_dims(tok)
            sign = 1 if i == 0 else -1
            factor = factor * f if sign > 0 else factor / f
            for k, v in d.items():
                dims[k] = dims.get(k, 0.0) + sign * v
            codes.append(code if sign > 0 else f"/{code}")
    return factor, {k: v for k, v in dims.items() if v}, "".join(c if c.startswith("/") or not i else "*" + c
                                                                 for i, c in enumerate(codes))


def same_dims(a: dict, b: dict) -> bool:
    keys = set(a) | set(b)
    return all(abs(float(a.get(k, 0)) - float(b.get(k, 0))) < 1e-9 for k in keys)


def dims_text(d: dict) -> str:
    """{M:1, L:-3} -> "M·L^-3"; {} -> "dimensionless"."""
    if not d:
        return "dimensionless"
    parts = []
    for k in sorted(d):
        v = d[k]
        parts.append(k if v == 1 else f"{k}^{v:g}")
    return "·".join(parts)


# ---------------------------------------------------------------------------------------------- typed attributes
# Identical to ruleset copilot_attribute_types (config/seed/copilot/workbook.yaml).
ATTRIBUTE_TYPES_DEFAULT: list[dict] = [
    {"attribute": "size_inch", "kind": "quantity", "unit": "in"},
    {"attribute": "size_mm", "kind": "quantity", "unit": "mm"},
    {"attribute": "rating", "kind": "number"},
    {"attribute": "schedule", "kind": "text"},
    {"attribute": "thickness", "kind": "quantity", "unit": "mm"},
    {"attribute": "length", "kind": "quantity", "unit": "m"},
    {"attribute": "material", "kind": "text"},
    {"attribute": "pipe_class", "kind": "text"},
    {"attribute": "standard", "kind": "text"},
    {"attribute": "face_finish", "kind": "text"},
    {"attribute": "*", "kind": "auto"},
]
_FRACTION = re.compile(r"(?<![\d.])(?P<w>\d+)(?:[\s-]+(?P<n>\d+)/(?P<d>\d+)|/(?P<d2>\d+))?(?:\.(?P<f>\d+))?")


def parse_number_text(text) -> tuple[float | None, str]:
    """First number in a text ('1 1/2"' -> 1.5, '3/4' -> 0.75, '1,250.5 kg' -> 1250.5) and the rest of the text."""
    if text is None or isinstance(text, bool):
        return None, ""
    if isinstance(text, (int, float)):
        return float(text), ""
    s = str(text).replace(",", "")
    m = _FRACTION.search(s)
    if not m:
        return None, s.strip()
    w = float(m.group("w"))
    if m.group("n"):
        if not int(m.group("d")):
            return None, s.strip()
        v = w + int(m.group("n")) / int(m.group("d"))
    elif m.group("d2"):
        if not int(m.group("d2")):
            return None, s.strip()
        v = w / int(m.group("d2"))
    elif m.group("f"):
        v = float(f"{m.group('w')}.{m.group('f')}")
    else:
        v = w
    return v, (s[:m.start()] + " " + s[m.end():]).strip()


def _unit_from_rest(rest: str) -> str | None:
    r = rest.strip().strip("()").strip()
    if not r:
        return None
    if r in ('"', "″", "”", "''"):
        return "in"
    e = lookup(r)
    return e["code"] if e else None


def attribute_types() -> list[dict]:
    rules = [r for r in load_rules("copilot_attribute_types") if isinstance(r, dict) and r.get("attribute")]
    return rules or list(ATTRIBUTE_TYPES_DEFAULT)


def typed_value(raw, spec: dict | None = None) -> dict | None:
    """One attribute text -> {value, unit?, kind, raw} by its type spec (kind quantity | number | text | auto)."""
    if raw in (None, "") or isinstance(raw, (dict, list)):
        return None
    spec = spec or {"kind": "auto"}
    kind = str(spec.get("kind") or "auto")
    text = re.sub(r"\s+", " ", str(raw)).strip()
    if kind == "text":
        return {"value": text, "kind": "text", "raw": text}
    num, rest = parse_number_text(raw)
    if kind == "number":
        return {"value": num, "kind": "number", "raw": text} if num is not None else \
            {"value": text, "kind": "text", "raw": text}
    if kind == "quantity":
        if num is None:
            return {"value": text, "kind": "text", "raw": text}
        return {"value": num, "unit": _unit_from_rest(rest) or spec.get("unit"), "kind": "quantity", "raw": text}
    # auto: "<number> <known unit>" -> quantity, a bare number -> number, else text
    if num is not None:
        u = _unit_from_rest(rest)
        if u:
            return {"value": num, "unit": u, "kind": "quantity", "raw": text}
        if not rest.strip():
            return {"value": num, "kind": "number", "raw": text}
    return {"value": text, "kind": "text", "raw": text}


def typed_attributes(attrs: dict | None) -> dict:
    """The attribute columns of a requirement as typed values {name: {value, unit?, kind, raw}}. Workbook metadata
    (identifiers, flags, keys starting with "_") is not an attribute column and is skipped."""
    specs = {str(r["attribute"]): r for r in attribute_types()}
    out: dict = {}
    for k, v in (attrs or {}).items():
        if str(k).startswith("_") or k in ("identifiers", "flags", "notes", "source", "row_kind", "unit_from_header"):
            continue
        tv = typed_value(v, specs.get(str(k)) or specs.get("*"))
        if tv is not None:
            out[str(k)] = tv
    return out


__all__ = ["DIMENSION_EXPONENTS", "UnitError", "attribute_types", "convert", "dims_text", "is_unit", "lookup",
           "normalize_unit", "parse_number_text", "registry", "same_dims", "si", "typed_attributes", "typed_value",
           "unit_in_text"]
