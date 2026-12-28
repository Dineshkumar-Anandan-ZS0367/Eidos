"""Docling Serve adapter (Docling runs as a separate service; we only use its HTTP API).

Usage:
    from eidos.docling.client import DoclingClient
    res = DoclingClient().convert(pdf_bytes, "toc_pages.pdf", do_ocr=False)
    doc = res.document            # DoclingDocument JSON (dict)
    for item in iter_items(doc): ...   # see eidos.docling.doc

To process a subset of pages, cut them into a small PDF first (eidos.docling.doc.slice_pdf) and keep the
page mapping: Docling page_no k (1-based) -> original page start_page + k - 1.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

import httpx

from eidos.registry import get_provider


@dataclass
class DoclingResult:
    status: str  # success | partial_success | skipped | failure
    document: dict  # DoclingDocument JSON (json_content)
    md: str | None
    processing_time: float | None
    errors: list = field(default_factory=list)
    raw: dict = field(default_factory=dict)
    request_options: dict = field(default_factory=dict)


class DoclingError(RuntimeError):
    pass


# request switches that convert() accepts as keyword arguments (None = leave the server default)
SWITCHES = ("do_picture_classification", "do_formula_enrichment", "do_pdf_heading_hierarchy", "do_code_enrichment",
            "do_chart_extraction")


def _form_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (dict, list, tuple)):
        return json.dumps(v)
    return str(v)


def encode_form(opts: dict) -> dict[str, str | list[str]]:
    """Options -> multipart form fields for /v1/convert/file. Lists become repeated fields (httpx: list
    value), bools "true"/"false", nested option objects (e.g. pdf_heading_hierarchy_options) JSON text,
    None values are left out (server default)."""
    form: dict[str, str | list[str]] = {}
    for k, v in opts.items():
        if v is None:
            continue
        if isinstance(v, (list, tuple)):
            form[k] = [_form_value(x) for x in v]
        else:
            form[k] = _form_value(v)
    return form


def resolve_endpoint(provider=None, base_url: str | None = None) -> tuple[str, str, str | None]:
    """(base_url, source, api_key) for Docling Serve.

    URL precedence: explicit argument > URL saved in Admin > EIDOS_DOCLING_URL (env / .env, when set) >
    `docling` provider row (seed) > http://localhost:5001. Running Docling on another machine therefore needs
    only EIDOS_DOCLING_URL (or the Admin screen).
    API key: saved in Admin > EIDOS_DOCLING_API_KEY > the provider's secret_ref (env EIDOS_SECRET_<REF>).
    A provider from eidos.registry.get_provider is already resolved (eidos.providers.resolve, `sources`)."""
    from eidos.settings import get_settings, resolve_secret

    st = get_settings()
    sources = getattr(provider, "sources", None) if provider is not None else None
    if base_url:
        url, src = base_url, "argument"
    elif isinstance(sources, dict) and provider.base_url:
        url = provider.base_url
        src = {"admin": "admin", "env": "env EIDOS_DOCLING_URL"}.get(sources.get("base_url"), "provider docling")
        from eidos.providers.resolve import api_key_for, clean_key

        return url.rstrip("/"), src, api_key_for(provider) or clean_key(st.docling_api_key) or None
    elif "docling_url" in st.model_fields_set and st.docling_url:
        url, src = st.docling_url, "env EIDOS_DOCLING_URL"
    elif provider is not None and provider.base_url:
        url, src = provider.base_url, "provider docling"
    else:
        url, src = "http://localhost:5001", "default"
    if isinstance(sources, dict):
        from eidos.providers.resolve import api_key_for, clean_key

        key = api_key_for(provider) or clean_key(st.docling_api_key)
    else:
        key = st.docling_api_key or (resolve_secret(provider.secret_ref) if provider is not None else None)
    return url.rstrip("/"), src, key or None


class DoclingClient:
    def __init__(self, provider_key: str = "docling", base_url: str | None = None, timeout_s: float | None = None,
                 default_options: dict | None = None):
        p = None
        try:
            p = get_provider(provider_key)
        except Exception:  # noqa: BLE001 - allow use without DB (tests)
            p = None
        self.base_url, self.url_source, api_key = resolve_endpoint(p, base_url)
        self.headers = {"X-Api-Key": api_key} if api_key else {}
        self.timeout_s = timeout_s or (p.timeout_s if p else 1800)
        self.defaults = {**((p.params or {}) if p else {}), **(default_options or {})}
        pol = (p.retry_policy if p else None) or {}
        self.max_attempts = int(pol.get("max_attempts", 2))
        self.backoff = float(pol.get("backoff_s", 5.0))

    # ------------------------------------------------------------------------------------------------
    def health(self) -> dict:
        try:
            t = time.time()
            with httpx.Client(timeout=10, headers=self.headers) as c:
                r = c.get(self.base_url + "/health")
                v = c.get(self.base_url + "/version") if r.status_code == 200 else None
            return {"ok": r.status_code == 200, "status": r.json() if r.status_code == 200 else r.text[:200],
                    "version": v.json() if v is not None and v.status_code == 200 else None, "url": self.base_url,
                    "url_source": self.url_source, "api_key": bool(self.headers),
                    "latency_ms": round((time.time() - t) * 1000)}
        except httpx.HTTPError as e:
            return {"ok": False, "error": repr(e), "url": self.base_url, "url_source": self.url_source}

    def capabilities(self) -> dict | None:
        """GET /v1/capabilities (presets, limits, whether an API key is required) - None if unavailable."""
        try:
            with httpx.Client(timeout=10, headers=self.headers) as c:
                r = c.get(self.base_url + "/v1/capabilities")
            return r.json() if r.status_code == 200 else None
        except httpx.HTTPError:
            return None

    def convert(self, pdf_bytes: bytes, filename: str = "document.pdf", *, do_ocr: bool | None = None,
                force_ocr: bool | None = None, table_mode: str | None = None, to_md: bool = False,
                extra: dict | None = None, do_picture_classification: bool | None = None,
                do_formula_enrichment: bool | None = None, do_pdf_heading_hierarchy: bool | None = None,
                do_code_enrichment: bool | None = None, do_chart_extraction: bool | None = None) -> DoclingResult:
        """Convert one PDF. The do_* switches are sent only when not None (profile docling.* decides)."""
        switches = {"do_picture_classification": do_picture_classification,
                    "do_formula_enrichment": do_formula_enrichment,
                    "do_pdf_heading_hierarchy": do_pdf_heading_hierarchy,
                    "do_code_enrichment": do_code_enrichment, "do_chart_extraction": do_chart_extraction}
        opts = {
            "to_formats": ["json", "md"] if to_md else ["json"],
            "image_export_mode": self.defaults.get("image_export_mode", "placeholder"),
            "do_ocr": self.defaults.get("do_ocr", False) if do_ocr is None else do_ocr,
            "force_ocr": bool(force_ocr) if force_ocr is not None else False,
            "table_mode": table_mode or self.defaults.get("table_mode", "accurate"),
            "do_table_structure": True,
            "include_images": False,
            "abort_on_error": False,
            **{k: v for k, v in self.defaults.items()
               if k not in ("do_ocr", "table_mode", "image_export_mode")},
            **{k: v for k, v in switches.items() if v is not None},
            **(extra or {}),
        }
        # httpx multipart: dict of str -> str | list[str] (repeated form fields for lists)
        form = encode_form(opts)
        last: Exception | None = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                with httpx.Client(timeout=self.timeout_s, headers=self.headers) as c:
                    r = c.post(self.base_url + "/v1/convert/file", data=form,
                               files={"files": (filename, pdf_bytes, "application/pdf")})
                if r.status_code >= 500:
                    raise DoclingError(f"docling HTTP {r.status_code}: {r.text[:300]}")
                if r.status_code in (401, 403):
                    raise DoclingError(f"docling rejected request HTTP {r.status_code}: API key missing or wrong "
                                       "(set EIDOS_DOCLING_API_KEY to the server's DOCLING_SERVE_API_KEY)")
                if r.status_code >= 400:  # permanent (bad request) - do not retry
                    raise DoclingError(f"docling rejected request HTTP {r.status_code}: {r.text[:300]}")
                data = r.json()
                docj = (data.get("document") or {})
                return DoclingResult(
                    status=data.get("status", "failure"), document=docj.get("json_content") or {},
                    md=docj.get("md_content"), processing_time=data.get("processing_time"),
                    errors=data.get("errors") or [], raw={k: v for k, v in data.items() if k != "document"},
                    request_options=opts,
                )
            except (httpx.TransportError, httpx.TimeoutException) as e:
                last = e
            except DoclingError as e:
                last = e
                if "rejected" in str(e):
                    raise
            if attempt < self.max_attempts:
                time.sleep(self.backoff * attempt)
        raise DoclingError(f"docling conversion failed after {self.max_attempts} attempts: {last!r}")
