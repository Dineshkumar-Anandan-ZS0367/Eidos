"""Per-page PDF work executed in worker processes (or inline). PyMuPDF only - no database access here.

Every chunk function takes (pdf_path, items, ...) and returns one dict per item with "index",
"page_number", "ok" and either results or "error". Per-page exceptions are caught here so one bad page
never loses the rest of the chunk. All parameters (thresholds, regexes) are passed in by the caller,
which reads them from the registry.
"""

from __future__ import annotations

import contextlib
import itertools
import math
import re
import unicodedata
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path

import pymupdf

from eidos.storage import FileStorage

# Generic PDF syntax: path-construction operators (l, c, v, y, re) - used only to *estimate* the number of
# vector segments on huge sheets where full path parsing would be too slow.
_PATH_OPS = re.compile(rb"(?<=\s)(?:l|c|v|y|re)(?=\s)")
# Generic number shapes: 12, 1.0, 2.1.3, 12/08/2023, 10,705, -3.5%
_NUMBER = re.compile(r"^[+-]?\d+(?:[.,:/-]\d+)*%?$")
_DIGITS = re.compile(r"\d+")
_WS = re.compile(r"\s+")

_DOC_CACHE: OrderedDict[str, pymupdf.Document] = OrderedDict()
_DOC_CACHE_SIZE = 2

with contextlib.suppress(Exception):  # keep worker logs quiet on malformed packs; failures are per page
    pymupdf.TOOLS.mupdf_display_errors(False)


def _doc(path: str) -> pymupdf.Document:
    d = _DOC_CACHE.get(path)
    if d is not None and not d.is_closed:
        _DOC_CACHE.move_to_end(path)
        return d
    d = pymupdf.open(path)
    _DOC_CACHE[path] = d
    while len(_DOC_CACHE) > _DOC_CACHE_SIZE:
        _, old = _DOC_CACHE.popitem(last=False)
        with contextlib.suppress(Exception):
            old.close()
    return d


def close_cached(path: str | None = None) -> None:
    for p in [path] if path else list(_DOC_CACHE):
        d = _DOC_CACHE.pop(p, None)
        if d is not None:
            with contextlib.suppress(Exception):
                d.close()


def _fail(item: dict, e: BaseException) -> dict:
    return {"index": item["index"], "page_number": item["page_number"], "ok": False,
            "error": f"{type(e).__name__}: {e}"[:2000]}


def _clean(s: str) -> str:
    return s.replace("\x00", "") if s else s


# ======================================================================================================
# register
# ======================================================================================================
def _compile_rules(rules: list[dict]) -> list[tuple[str, re.Pattern, dict]]:
    out = []
    for r in rules:
        f = 0
        if "i" in r.get("flags", ""):
            f |= re.IGNORECASE
        out.append((r["id"], re.compile(r["regex"], f | re.MULTILINE), r.get("then") or {}))
    return out


def label_candidates(text: str, compiled: list[tuple[str, re.Pattern, dict]]) -> list[dict]:
    """Printed page-label candidates ("Page 3 of 12", "Sheet 2 of 5", "Sheet 4") in rule order, then text
    order. Each: {n, total, kind, rule, text, label, pos}."""
    out = []
    for rid, rx, then in compiled:
        for m in rx.finditer(text or ""):
            g = {k: v for k, v in m.groupdict().items() if v is not None}
            try:
                n = int(g["n"])
                total = int(g["total"]) if g.get("total") else None
            except (KeyError, TypeError, ValueError):
                continue
            fmt = then.get("label") or "{n}"
            try:
                label = fmt.format(n=n, total=total if total is not None else "")
            except (KeyError, IndexError, ValueError):
                label = _WS.sub(" ", m.group(0)).strip()
            out.append({"n": n, "total": total, "kind": then.get("kind") or rid, "rule": rid,
                        "text": _WS.sub(" ", m.group(0)).strip(), "label": label.strip()[:64], "pos": m.start()})
    return out


def register_chunk(path: str, items: list[dict], stamp_rules: list[dict],
                   label_rules: list[dict] | None = None) -> list[dict]:
    """Page geometry + page-number stamp candidates (pack stamp) + printed-label candidates (the document's
    own page / sheet counter). stamp_rules / label_rules: [{id, regex, flags, then}]."""
    compiled = [(rid, rx) for rid, rx, _ in _compile_rules(stamp_rules)]
    label_compiled = _compile_rules(label_rules or [])
    doc = _doc(path)
    out = []
    for it in items:
        try:
            page = doc.load_page(it["index"])
            rect = page.rect
            text = page.get_text("text", flags=pymupdf.TEXTFLAGS_TEXT)
            stamps = []
            for rid, rx in compiled:
                for m in rx.finditer(text):
                    g = m.groupdict()
                    try:
                        n, total = int(g["n"]), int(g["total"])
                    except (KeyError, TypeError, ValueError):
                        continue
                    stamps.append({"n": n, "total": total, "rule": rid, "text": _WS.sub(" ", m.group(0))})
            out.append({"index": it["index"], "page_number": it["page_number"], "ok": True,
                        "width": round(rect.width, 3), "height": round(rect.height, 3),
                        "rotation": int(page.rotation) % 360, "stamps": stamps,
                        "labels": label_candidates(text, label_compiled)})
        except Exception as e:  # noqa: BLE001
            out.append(_fail(it, e))
    return out


# ======================================================================================================
# render
# ======================================================================================================
def render_chunk(path: str, items: list[dict], storage_root: str) -> list[dict]:
    """items: {index, page_number, dpi, thumb_px, render_key, thumb_key}"""
    doc = _doc(path)
    store = FileStorage(Path(storage_root))
    out = []
    for it in items:
        try:
            page = doc.load_page(it["index"])
            rect = page.rect
            pix = page.get_pixmap(dpi=it["dpi"], alpha=False)
            render_uri = store.put_bytes(it["render_key"], pix.tobytes("png"))
            w, h = pix.width, pix.height
            del pix
            s = it["thumb_px"] / max(rect.width, rect.height, 1.0)
            tp = page.get_pixmap(matrix=pymupdf.Matrix(s, s), alpha=False)
            thumb_uri = store.put_bytes(it["thumb_key"], tp.tobytes("png"))
            out.append({"index": it["index"], "page_number": it["page_number"], "ok": True,
                        "render_uri": render_uri, "thumb_uri": thumb_uri, "width": w, "height": h,
                        "thumb_w": tp.width, "thumb_h": tp.height, "dpi": it["dpi"],
                        "page_w": rect.width, "page_h": rect.height, "rotation": int(page.rotation) % 360})
        except Exception as e:  # noqa: BLE001
            out.append(_fail(it, e))
    return out


# ======================================================================================================
# triage
# ======================================================================================================
@lru_cache(maxsize=4096)
def _script(c: str) -> str:
    if c < "\x80":
        return "latin"
    name = unicodedata.name(c, "")
    return name.split(" ", 1)[0].lower() if name else "unknown"


def _wordchar(c: str) -> bool:
    return c.isalnum() or unicodedata.category(c)[0] == "M"


def text_metrics(text: str, params: dict) -> dict:
    """Language-agnostic text-layer quality: share of tokens that look like words / numbers / identifiers
    versus symbol soup, plus bad-character density and script counts."""
    script_keys = list(params.get("script_keys") or [])
    scripts: dict[str, int] = {k: 0 for k in script_keys}
    scripts["other"] = 0
    bad = 0
    chars = 0
    for c in text:
        if c.isspace():
            continue
        chars += 1
        cat = unicodedata.category(c)
        if c == "�" or cat in ("Co", "Cc", "Cn", "Cs"):
            bad += 1
            continue
        if c.isalpha() or cat[0] == "M":
            sc = _script(c)
            scripts[sc if sc in scripts and sc != "other" else "other"] += 1
    alnum_min = float(params["token_alnum_min"])
    neutral_max = int(params["neutral_symbol_max_len"])
    good = garbled = 0
    for tok in text.split():
        i, j = 0, len(tok)
        while i < j and not _wordchar(tok[i]):
            i += 1
        while j > i and not _wordchar(tok[j - 1]):
            j -= 1
        core = tok[i:j]
        if not core:
            if len(tok) > neutral_max:
                garbled += 1
            continue
        if _NUMBER.match(core):
            good += 1
            continue
        n_word = sum(1 for c in core if _wordchar(c))
        if n_word / len(core) < alnum_min:
            garbled += 1
            continue
        letters = [c for c in core if c.isalpha()]
        if len({_script(c) for c in letters}) > 1:
            garbled += 1
            continue
        switches = sum(1 for a, b in itertools.pairwise(letters) if a.islower() and b.isupper())
        if switches >= 2 or (len(core) >= 4 and len(set(core)) == 1) or "�" in core:
            garbled += 1
            continue
        good += 1
    judged = good + garbled
    garbled_ratio = garbled / judged if judged else 0.0
    bad_ratio = bad / chars if chars else 0.0
    quality = max(0.0, (good / judged if judged else 0.0) - bad_ratio)
    return {"text_chars": chars, "tokens": judged, "good_tokens": good, "garbled_tokens": garbled,
            "garbled_ratio": round(garbled_ratio, 4), "bad_char_ratio": round(bad_ratio, 4),
            "text_quality": round(quality, 4), "script_counts": scripts}


def _content_xrefs(page: pymupdf.Page) -> list[int]:
    xs = list(page.get_contents())
    with contextlib.suppress(Exception):
        xs += [x[0] for x in page.get_xobjects()]
    return xs


def _content_size(doc: pymupdf.Document, xrefs: list[int]) -> int:
    total = 0
    for x in xrefs:
        with contextlib.suppress(Exception):
            t, v = doc.xref_get_key(x, "Length")
            total += int(v) if t == "int" else len(doc.xref_stream_raw(x) or b"")
    return total


def _estimate_paths(doc: pymupdf.Document, xrefs: list[int]) -> int:
    n = 0
    for x in xrefs:
        with contextlib.suppress(Exception):
            n += sum(1 for _ in _PATH_OPS.finditer(doc.xref_stream(x) or b""))
    return n


def _vector_stats(paths: list[dict], params: dict) -> dict:
    tol = float(params["line_axis_tol_pt"])
    min_len = float(params["line_min_len_pt"])
    hs: set[int] = set()
    vs: set[int] = set()
    segments = 0
    for p in paths:
        for it in p.get("items", ()):
            segments += 1
            op = it[0]
            if op == "l":
                (x0, y0), (x1, y1) = it[1], it[2]
                dx, dy = abs(x1 - x0), abs(y1 - y0)
                if dy <= tol and dx >= min_len:
                    hs.add(round((y0 + y1) / 2))
                elif dx <= tol and dy >= min_len:
                    vs.add(round((x0 + x1) / 2))
            elif op == "re":
                x0, y0, x1, y1 = it[1]
                w, h = abs(x1 - x0), abs(y1 - y0)
                if h <= tol and w >= min_len:
                    hs.add(round((y0 + y1) / 2))
                elif w <= tol and h >= min_len:
                    vs.add(round((x0 + x1) / 2))
                else:
                    if w >= min_len:
                        hs.update((round(y0), round(y1)))
                    if h >= min_len:
                        vs.update((round(x0), round(x1)))
    norm = float(params["table_line_norm"])
    score = min(1.0, min(len(hs), len(vs)) / norm) if norm > 0 else 0.0
    return {"vector_segments": segments, "h_rulings": len(hs), "v_rulings": len(vs),
            "table_line_score": round(score, 3)}


def _tr(bbox, m, rotated: bool) -> pymupdf.Rect:
    r = pymupdf.Rect(bbox)
    return r * m if rotated else r


def norm_line(text: str) -> str:
    """Boilerplate key: lower-case, digits -> '#', collapsed whitespace."""
    return _WS.sub(" ", _DIGITS.sub("#", text.lower())).strip()


def analyze_page(doc: pymupdf.Document, index: int, page_number: int, params: dict) -> tuple[dict, dict]:
    """Returns (words_json, result)."""
    page = doc.load_page(index)
    rect = page.rect
    pw, ph = float(rect.width), float(rect.height)
    rot = int(page.rotation) % 360
    m = page.rotation_matrix
    rotated = rot != 0

    tp = page.get_textpage(flags=pymupdf.TEXTFLAGS_WORDS)
    words = []
    for w in page.get_text("words", textpage=tp):
        r = _tr(w[:4], m, rotated)
        words.append([round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2), _clean(w[4]),
                      int(w[5]), int(w[6]), int(w[7])])
    d = page.get_text("dict", textpage=tp)
    lines = []
    for b in d.get("blocks", ()):
        if b.get("type", 0) != 0:
            continue
        for li, ln in enumerate(b.get("lines", ())):
            spans = ln.get("spans", ())
            text = _clean("".join(s.get("text", "") for s in spans))
            if not text.strip():
                continue
            r = _tr(ln["bbox"], m, rotated)
            size = max((float(s.get("size", 0)) for s in spans), default=0.0)
            bold = any((int(s.get("flags", 0)) & 16) or "bold" in str(s.get("font", "")).lower() for s in spans)
            lines.append({"text": text, "bbox": [round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2)],
                          "block": int(b.get("number", 0)), "line": li, "size": round(size, 2),
                          "bold": bool(bold)})
    full_text = _clean(page.get_text("text", textpage=tp, sort=True))
    words_json = {"page_number": page_number, "page_w": round(pw, 3), "page_h": round(ph, 3), "rotation": rot,
                  "coord": "pt_topleft_displayed", "words": words, "lines": lines}

    tm = text_metrics(full_text, params)

    # ---- vectors / images (capped on huge content) ------------------------------------------------
    xrefs = _content_xrefs(page)
    csize = _content_size(doc, xrefs)
    estimated = csize > int(params["vector_parse_max_bytes"])
    page_area = max(pw * ph, 1.0)
    if estimated:
        vector_paths = _estimate_paths(doc, xrefs)
        vstats = {"vector_segments": vector_paths, "vector_path_objects": None, "h_rulings": None,
                  "v_rulings": None, "table_line_score": 0.0}
        try:
            image_count = len(page.get_images(full=False))
        except Exception:  # noqa: BLE001
            image_count = 0
        max_cov = tot_cov = 0.0
    else:
        paths = page.get_cdrawings()
        vstats = _vector_stats(paths, params)
        vector_paths = vstats["vector_segments"]
        vstats["vector_path_objects"] = len(paths)
        infos = page.get_image_info()
        image_count = len(infos)
        max_cov = tot_cov = 0.0
        for inf in infos:
            r = _tr(inf["bbox"], m, rotated)
            r.intersect(rect)
            if r.is_empty or r.is_infinite:
                continue
            cov = (r.width * r.height) / page_area
            max_cov = max(max_cov, cov)
            tot_cov += cov
    scan_like = max_cov >= float(params["scan_image_coverage_min"])

    # ---- layout signals for rules -----------------------------------------------------------------
    ordered = sorted(lines, key=lambda x: (round(x["bbox"][1] / 4), x["bbox"][0]))
    top_limit = ph * float(params["top_text_fraction"])
    head_chars = int(params["head_chars"])
    top_text = " | ".join(x["text"].strip() for x in ordered if x["bbox"][1] <= top_limit)[:head_chars]
    first_lines = " | ".join(x["text"].strip() for x in ordered[: int(params["first_lines"])])[:head_chars]
    large = float(params["large_text_min_size"])
    max_size = max((x["size"] for x in lines), default=0.0)
    line_keys: dict[str, list] = {}
    min_chars = int(params["boilerplate_min_line_chars"])
    for x in lines:
        k = norm_line(x["text"])
        if len(k) >= min_chars and k not in line_keys:
            line_keys[k] = [x["text"].strip(), len("".join(x["text"].split()))]

    long_side, short_side = max(pw, ph), min(pw, ph)
    metrics = {
        **tm,
        "word_count": len(words),
        "line_count": len(lines),
        "has_text_layer": tm["text_chars"] > 0,
        "image_count": image_count,
        "max_image_coverage": round(max_cov, 4),
        "total_image_coverage": round(min(1.0, tot_cov), 4),
        "scan_like": scan_like,
        "vector_paths": vector_paths,
        "vector_estimated": estimated,
        "content_bytes": csize,
        **vstats,
        "max_font_size": round(max_size, 2),
        "large_text_lines": sum(1 for x in lines if x["size"] >= large),
        "orientation": "landscape" if pw > ph * 1.02 else ("portrait" if ph > pw * 1.02 else "square"),
        "long_side_pt": round(long_side, 2),
        "short_side_pt": round(short_side, 2),
        "rotation": rot,
    }
    result = {"metrics": metrics, "full_text": full_text, "top_text": top_text, "first_lines": first_lines,
              "text_head": full_text[:head_chars], "line_keys": line_keys, "page_w": pw, "page_h": ph}
    return words_json, result


def triage_chunk(path: str, items: list[dict], storage_root: str, params: dict) -> list[dict]:
    """items: {index, page_number, words_key}"""
    doc = _doc(path)
    store = FileStorage(Path(storage_root))
    out = []
    for it in items:
        try:
            words_json, res = analyze_page(doc, it["index"], it["page_number"], params)
            uri = store.put_json(it["words_key"], words_json)
            out.append({"index": it["index"], "page_number": it["page_number"], "ok": True,
                        "words_uri": uri, **res})
        except Exception as e:  # noqa: BLE001
            out.append(_fail(it, e))
    return out


def render_dpi(long_side_pt: float, page_w: float, page_h: float, render_cfg: dict) -> int:
    """DPI from profile render.dpi_by_long_side, capped so the image stays under render.max_pixels."""
    tiers = sorted(render_cfg.get("dpi_by_long_side") or [], key=lambda t: t["max_pt"])
    if not tiers:
        raise ValueError("profile setting render.dpi_by_long_side is missing")
    dpi = tiers[-1]["dpi"]
    for t in tiers:
        if long_side_pt <= t["max_pt"]:
            dpi = t["dpi"]
            break
    max_px = render_cfg.get("max_pixels")
    if max_px and page_w > 0 and page_h > 0:
        px = (page_w * dpi / 72.0) * (page_h * dpi / 72.0)
        if px > max_px:
            dpi = max(1, math.floor(72.0 * math.sqrt(max_px / (page_w * page_h))))
    return int(dpi)
