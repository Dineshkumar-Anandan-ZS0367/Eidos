"""Engineer-facing wording. Presentation only - no processing logic lives here.

Stage labels come from the stage registry (StageDef.label) when available; the table below is the fallback
for stages whose module is not importable yet (the stage *names* are a contract, see pipeline/all_stages.py).
"""

from __future__ import annotations

# stage name -> (order, engineer label). Fallback only; registry labels win.
STAGE_FALLBACK: dict[str, tuple[int, str]] = {
    "register_pages": (10, "Preparing pages"),
    "render": (20, "Preparing pages"),
    "triage": (30, "Preparing pages"),
    "toc": (40, "Reading document structure"),
    "toc_assign": (45, "Reading document structure"),
    "docling_extract": (50, "Organizing page information"),
    "drawing_extract": (55, "Organizing page information"),
    "vlm_diagrams": (60, "Analyzing diagrams"),
    "references": (70, "Connecting engineering information"),
    "entities": (75, "Connecting engineering information"),
    "toc_enrich": (80, "Preparing search index"),
    "index": (90, "Preparing search index"),
    "validate": (95, "Quality checks"),
}

# Short, plain description of what each stage does (shown next to the label in the progress table).
STAGE_HINT: dict[str, str] = {
    "register_pages": "page list, sizes and printed page stamps",
    "render": "page images and thumbnails",
    "triage": "page type, text quality, scanned pages",
    "toc": "table of contents",
    "toc_assign": "pages matched to TOC documents",
    "docling_extract": "text, clauses and tables",
    "drawing_extract": "title blocks, notes, datasheet fields",
    "vlm_diagrams": "diagram components and connections",
    "references": "cross-references between documents",
    "entities": "equipment, tags and their relations",
    "toc_enrich": "document summaries and key terms",
    "index": "search index",
    "validate": "coverage and consistency report",
}

VERSION_STATUS_LABEL = {
    "registered": "Queued",
    "queued": "Queued",
    "ready": "Ready to explore",
    "needs_review": "Needs review",
    "failed": "Failed",
}

STATUS_COLOR = {  # st.badge colours
    "Queued": "gray",
    "Ready to explore": "green",
    "Needs review": "orange",
    "Failed": "red",
}


def stage_label(stage: str, registry_labels: dict[str, str] | None = None) -> str:
    if registry_labels and stage in registry_labels:
        return registry_labels[stage]
    return STAGE_FALLBACK.get(stage, (999, stage.replace("_", " ").capitalize()))[1]


def version_status_label(status: str | None, registry_labels: dict[str, str] | None = None) -> str:
    """version.status holds 'registered' | <stage name while running> | 'ready' | 'needs_review' | 'failed'."""
    if not status:
        return "Queued"
    if status in VERSION_STATUS_LABEL:
        return VERSION_STATUS_LABEL[status]
    return stage_label(status, registry_labels)


def status_color(label: str) -> str:
    return STATUS_COLOR.get(label, "blue")


def failure_hint(message: str | None, default: str = "Open Quality to see the failed pages and retry them.") -> str:
    """Turn a raw error into an actionable sentence for engineers."""
    m = (message or "").lower()
    if any(k in m for k in ("connect", "refused", "unreachable", "name or service", "timed out", "timeout")):
        return ("A processing service did not respond. Check service health in Admin "
                "(Docling / model endpoint), then retry the stage from Quality.")
    if any(k in m for k in ("no such file", "not found", "filenotfound")):
        return "The source file could not be found. Check the file path, then re-register or retry."
    if any(k in m for k in ("password", "encrypted", "damaged", "malformed", "syntax error")):
        return "The PDF looks damaged or protected on some pages. Retry the failed pages; if it persists, flag it."
    if any(k in m for k in ("unknown stages",)):
        return "That processing step is not installed yet."
    return default


# ------------------------------------------------------------------------------------------- verification
VERIFIED_OK = {"accepted", "verified", "auto_verified", "ok", "matched", "confirmed"}
VERIFIED_WARN = {"needs_review", "mismatch", "partial", "suspect", "flagged"}


def verification_badge(status: str | None, in_file: bool | None = True) -> tuple[str, str]:
    """-> (text, colour) for a TOC node or object."""
    if in_file is False:
        return "– not in this file", "gray"
    s = (status or "unverified").lower()
    if s == "corrected":
        return "✓ corrected by engineer", "green"
    if s in VERIFIED_OK:
        return "✓ verified", "green"
    if s in VERIFIED_WARN:
        return "⚠ needs review", "orange"
    if s == "rejected":
        return "✗ rejected", "red"
    return "· not checked", "gray"


OBJECT_STATUS_LABEL = {
    "unverified": "Not reviewed",
    "accepted": "Confirmed",
    "rejected": "Rejected",
    "corrected": "Corrected",
    "needs_review": "Flagged for review",
}


def object_status_label(status: str | None) -> str:
    return OBJECT_STATUS_LABEL.get(status or "unverified", status or "Not reviewed")


def confidence_label(conf: float | None) -> str:
    """Extractor confidence is not calibrated - show it as a coarse band, never as a probability."""
    if conf is None:
        return "–"
    if conf >= 0.85:
        return "high"
    if conf >= 0.6:
        return "medium"
    return "low"


TEXT_LAYER_LABEL = {
    "good": "Good text layer",
    "poor": "Poor text layer",
    "none": "No text layer",
    "ocr_existing": "Scanned with existing OCR text",
}


def text_layer_label(v: str | None) -> str:
    return TEXT_LAYER_LABEL.get(v or "", v or "unknown")


def humanize(key: str | None) -> str:
    """'civil_detail' -> 'Civil detail'; keeps acronyms short (pid -> P&ID handled by taxonomy labels)."""
    if not isinstance(key, str) or not key:  # None / pandas NaN for empty DB values
        return "–"
    return key.replace("_", " ").strip().capitalize()


def _first(d: dict, *keys):
    for k in keys:
        v = d.get(k)
        if v not in (None, "", [], {}):
            return v
    return None


REASON_TEXT = {
    "start_page_offset": "The document seems to start on a different page than the TOC says",
    "mismatch": "Neither the document number nor the title was found on its first page",
    "not_in_file": "The document's pages are not in this file",
    "nothing_to_check": "The entry has no document number or title to check",
}


def verification_reason(verification: dict | None) -> tuple[str | None, str | None]:
    """Extract (reason, suggested correction) from a TOC node verification dict, whatever its exact shape."""
    v = verification or {}
    reason = _first(v, "reason", "reasons", "issues", "issue", "message", "notes")
    if isinstance(reason, str):
        if reason in REASON_TEXT:
            reason = REASON_TEXT[reason]
        elif reason.startswith("generated:"):
            reason = "Entry created from the pack layout (" + humanize(reason.split(":", 1)[1]) + ")"
    if reason is None and v.get("doc_number_found") is False and v.get("suggested_start_page"):
        reason = "The title matches, but the document number appears on a neighbouring page"
    if isinstance(reason, list):
        reason = "; ".join(str(r if not isinstance(r, dict) else r.get("message") or r) for r in reason)
    sugg = _first(v, "suggested_correction", "suggestion", "suggested", "correction")
    if sugg is None:
        parts = {k: v[k] for k in v if k.startswith("suggested_") and v[k] not in (None, "")}
        if parts:
            sugg = ", ".join(f"{humanize(k.removeprefix('suggested_'))}: {val}" for k, val in parts.items())
    if isinstance(sugg, dict):
        sugg = ", ".join(f"{humanize(k)}: {val}" for k, val in sugg.items())
    return (str(reason) if reason is not None else None), (str(sugg) if sugg is not None else None)


METHOD_LABEL = {
    "docling": "Document layout reader",
    "rules": "Read from text layer",
    "vlm": "Diagram reader (AI)",
    "hybrid": "Combined readers",
    "manual": "Entered by engineer",
    "llm": "Language model",
}


def method_label(m: str | None) -> str:
    if not m:
        return "–"
    base = m.split(":")[0]
    return METHOD_LABEL.get(base, humanize(m))


def page_size_label(width_pt: float | None, height_pt: float | None) -> str:
    """Approximate ISO sheet size from points (presentation only)."""
    if not width_pt or not height_pt:
        return "–"
    long_mm = max(width_pt, height_pt) * 25.4 / 72
    short_mm = min(width_pt, height_pt) * 25.4 / 72
    sizes = [("A4", 297), ("A3", 420), ("A2", 594), ("A1", 841), ("A0", 1189)]
    name = next((n for n, lm in sizes if long_mm <= lm * 1.06), "oversize")
    orient = "landscape" if width_pt > height_pt else "portrait"
    return f"{name} {orient} ({round(short_mm)}×{round(long_mm)} mm)"
