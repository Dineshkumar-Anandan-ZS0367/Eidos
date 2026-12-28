"""Admin (restricted) - providers + health checks, profiles, rulesets, taxonomies, prompts, audit history.

Every change writes a config_audit row. Versioned config is never overwritten in place. Secrets are never
shown or stored - only the secret reference name (value comes from env EIDOS_SECRET_<REF>).
"""

from __future__ import annotations

import hmac
import json
import os

import pandas as pd
import streamlit as st
from uikit import cache, widgets

from eidos.ui_data import read, write

ACTOR_KEY = "admin_actor"


def _unlocked() -> bool:
    pw = os.environ.get("EIDOS_UI_ADMIN_PASSWORD")
    if st.session_state.get("admin_ok"):
        return True
    c1, c2 = st.columns([2, 3], vertical_alignment="bottom")
    if pw:
        entered = c1.text_input("Admin password", type="password", key="admin_pw")
        if entered and hmac.compare_digest(entered, pw):
            st.session_state["admin_ok"] = True
            st.rerun()
        elif entered:
            c2.error("Wrong password.")
    else:
        if c1.toggle("Enable editing", key="admin_toggle"):
            st.session_state["admin_ok"] = True
            st.rerun()
        c2.caption("No admin password configured (set EIDOS_UI_ADMIN_PASSWORD to restrict this page).")
    return False


def _json_input(label: str, value, key: str, height: int = 260):
    txt = st.text_area(label, json.dumps(value, indent=2, ensure_ascii=False), height=height, key=key)
    try:
        return json.loads(txt), None
    except ValueError as e:
        return None, f"{label}: invalid JSON ({e})"


def _actor() -> str:
    return st.session_state.get(ACTOR_KEY) or "admin"


def _done(msg: str) -> None:
    read_cache_clear()
    st.toast(msg, icon=":material/check:")
    st.rerun()


def read_cache_clear() -> None:
    cache.clear_all()
    _providers.clear()
    _profiles.clear()
    _rulesets.clear()
    _taxonomies.clear()
    _prompts.clear()


@st.cache_data(ttl=30, show_spinner=False)
def _providers():
    return read.providers()


@st.cache_data(ttl=30, show_spinner=False)
def _profiles():
    return read.profiles()


@st.cache_data(ttl=30, show_spinner=False)
def _rulesets():
    return read.rulesets()


@st.cache_data(ttl=30, show_spinner=False)
def _taxonomies():
    return read.taxonomies()


@st.cache_data(ttl=30, show_spinner=False)
def _prompts():
    return read.prompts()


# --------------------------------------------------------------------------------------------- providers
def _health(p: dict) -> None:
    if p["kind"] == "docling":
        if st.button("Check Docling service", key=f"hc_{p['id']}", icon=":material/monitor_heart:"):
            try:
                from eidos.docling.client import DoclingClient

                res = DoclingClient(provider_key=p["provider_key"]).health()
            except Exception as e:  # noqa: BLE001
                res = {"ok": False, "error": repr(e)}
            (st.success if res.get("ok") else st.error)("Docling is up" if res.get("ok") else "Docling not reachable")
            widgets.pretty_json(res, expanded=1)
    elif p["kind"] in ("vlm", "llm") and p["adapter"] in ("openai_compatible", "anthropic_messages"):
        st.caption("Sends one tiny request to the endpoint - only when you click.")
        if st.button("Send test request", key=f"hc_{p['id']}", icon=":material/send:"):
            try:
                from eidos.providers import get_chat_client

                r = get_chat_client(p["provider_key"]).chat(
                    [{"role": "user", "content": "Reply with the single word OK."}], max_tokens=8)
                st.success(f"Endpoint answered in {r.latency_s:.2f} s (model {r.model}): {r.content[:80]!r}")
            except Exception as e:  # noqa: BLE001
                st.error(f"Test request failed: {e}")
    else:
        st.caption("No live check for this provider type.")


def _providers_tab(editable: bool) -> None:
    rows = _providers()
    if not rows:
        widgets.empty("No providers configured", "Run `uv run eidos seed`.")
        return
    from eidos.settings import get_settings, resolve_secret

    s = get_settings()
    from eidos.docling.client import resolve_endpoint

    try:
        from eidos.registry import get_provider

        d_url, d_src, d_key = resolve_endpoint(get_provider("docling"))
    except Exception:  # noqa: BLE001 - config not seeded yet
        d_url, d_src, d_key = s.docling_url, "env", s.docling_api_key
    st.caption(f"Infrastructure (env): Qdrant {s.qdrant_url} · Docling {d_url} (from {d_src}"
               f"{', API key set' if d_key else ''}) · storage {s.storage_root}")
    if st.button("Check Qdrant", key="hc_qdrant", icon=":material/monitor_heart:"):
        try:
            import httpx

            r = httpx.get(s.qdrant_url.rstrip("/") + "/collections", timeout=5)
            cols = [c["name"] for c in r.json().get("result", {}).get("collections", [])]
            st.success(f"Qdrant is up · collections: {', '.join(cols) or 'none'}")
        except Exception as e:  # noqa: BLE001
            st.error(f"Qdrant not reachable: {e}")
    for p in rows:
        state_txt = "active" if p["active"] else "inactive"
        with st.expander(f"{p['provider_key']} · {p['kind']} · {p['model_name'] or p['adapter']} · {state_txt}"):
            sref = p["secret_ref"]
            secret_state = ("no secret needed" if not sref else
                            ("secret present in environment" if resolve_secret(sref) else
                             f"secret NOT set (env EIDOS_SECRET_{sref.upper()})"))
            st.caption(f"Adapter {p['adapter']} · {secret_state}")
            with st.form(f"prov_{p['id']}", border=False):
                c1, c2 = st.columns(2)
                base_url = c1.text_input("Endpoint URL", p["base_url"] or "")
                model = c2.text_input("Model name", p["model_name"] or "")
                c3, c4, c5 = st.columns(3)
                secret_ref = c3.text_input("Secret reference (name only)", sref or "",
                                           help="Name of the secret; the value is read from env EIDOS_SECRET_<NAME>")
                timeout = c4.number_input("Timeout (s)", 1.0, 7200.0, float(p["timeout_s"] or 120))
                conc = c5.number_input("Max parallel requests", 1, 256, int(p["max_concurrency"] or 1))
                c6, c7, c8 = st.columns(3)
                vision = c6.checkbox("Accepts images", bool(p["supports_vision"]))
                jschema = c7.checkbox("Structured JSON output", bool(p["supports_json_schema"]))
                active = c8.checkbox("Active", bool(p["active"]))
                params, e1 = _json_input("Parameters (JSON)", p["params"] or {}, f"pp_{p['id']}", 160)
                retry, e2 = _json_input("Retry policy (JSON)", p["retry_policy"] or {}, f"pr_{p['id']}", 100)
                if st.form_submit_button("Save changes", disabled=not editable):
                    if e1 or e2:
                        st.error(e1 or e2)
                    else:
                        try:
                            write.update_provider(p["id"], {
                                "base_url": base_url or None, "model_name": model or None,
                                "secret_ref": secret_ref.strip() or None, "timeout_s": float(timeout),
                                "max_concurrency": int(conc), "supports_vision": vision,
                                "supports_json_schema": jschema, "active": active, "params": params,
                                "retry_policy": retry}, actor=_actor())
                            _done(f"Saved {p['provider_key']}")
                        except ValueError as e:
                            st.error(str(e))
            _health(p)


# --------------------------------------------------------------------------------------------- versioned
def _versions_table(rows: list[dict], cols: list[str], key: str) -> dict | None:
    df = pd.DataFrame([{c: r.get(c) for c in cols} for r in rows])
    ev = st.dataframe(df, hide_index=True, on_select="rerun", selection_mode="single-row", key=key,
                      height=min(260, 38 + 35 * len(df)))
    sel = ev.selection.rows if ev is not None else []
    if sel:
        return rows[sel[0]]
    act = [r for r in rows if r.get("active") or r.get("status") == "active"]
    return act[0] if act else rows[0]


def _profiles_tab(editable: bool) -> None:
    rows = _profiles()
    if not rows:
        widgets.empty("No processing profiles", "Run `uv run eidos seed`.")
        return
    key = st.selectbox("Profile", sorted({r["profile_key"] for r in rows}), key="adm_prof_key")
    vers = [r for r in rows if r["profile_key"] == key]
    cur = _versions_table(vers, ["version", "name", "active", "created_at"], f"adm_prof_tbl_{key}")
    st.caption(f"Editing from version {cur['version']}. Saving creates version {max(r['version'] for r in vers) + 1} "
               "and makes it active; documents already processed keep their recorded settings.")
    with st.form(f"adm_prof_form_{key}_{cur['version']}", border=False):
        name = st.text_input("Name", cur["name"])
        settings, err = _json_input("Settings (JSON)", cur["settings"] or {}, f"adm_prof_json_{cur['id']}", 420)
        c1, c2 = st.columns(2)
        save = c1.form_submit_button("Save as new version", type="primary", disabled=not editable)
        act = c2.form_submit_button(f"Make version {cur['version']} active", disabled=not editable or cur["active"])
    if save:
        if err:
            st.error(err)
        elif settings == cur["settings"] and name == cur["name"]:
            st.info("No changes.")
        else:
            try:
                r = write.new_profile_version(key, settings, name=name, actor=_actor())
                _done(f"Saved {key} version {r['version']}")
            except (ValueError, TypeError) as e:
                st.error(str(e))
    if act:
        write.activate_version("processing_profiles", cur["id"], actor=_actor())
        _done(f"{key} version {cur['version']} is active")


def _rulesets_tab(editable: bool) -> None:
    rows = _rulesets()
    if not rows:
        widgets.empty("No rulesets", "Run `uv run eidos seed`.")
        return
    key = st.selectbox("Ruleset", sorted({r["ruleset_key"] for r in rows}), key="adm_rs_key")
    vers = [r for r in rows if r["ruleset_key"] == key]
    cur = _versions_table(vers, ["version", "description", "active", "created_at"], f"adm_rs_tbl_{key}")
    st.caption("Rules use the safe matcher (no code). Saving validates the rules and creates a new version.")
    with st.form(f"adm_rs_form_{key}_{cur['version']}", border=False):
        desc = st.text_input("Description", cur["description"] or "")
        rules, err = _json_input("Rules (JSON list)", cur["rules"] or [], f"adm_rs_json_{cur['id']}", 420)
        c1, c2, c3 = st.columns(3)
        check = c1.form_submit_button("Validate")
        save = c2.form_submit_button("Save as new version", type="primary", disabled=not editable)
        act = c3.form_submit_button(f"Make version {cur['version']} active", disabled=not editable or cur["active"])
    if check or save:
        errs = [err] if err else write.validate_rules(rules)
        if errs:
            st.error("Rules are not valid:\n\n" + "\n".join(f"- {e}" for e in errs))
        elif check:
            st.success(f"{len(rules)} rule(s) valid.")
        elif rules == cur["rules"] and desc == (cur["description"] or ""):
            st.info("No changes.")
        else:
            r = write.new_ruleset_version(key, rules, description=desc, actor=_actor())
            _done(f"Saved {key} version {r['version']}")
    if act:
        write.activate_version("config_rulesets", cur["id"], actor=_actor())
        _done(f"{key} version {cur['version']} is active")
    with st.expander("Try the rules on sample data"):
        sample, serr = _json_input("Sample input (JSON object)", {"page_family": "drawing"}, f"adm_rs_sample_{key}", 120)
        if st.button("Evaluate", key=f"adm_rs_eval_{key}"):
            if serr:
                st.error(serr)
            else:
                from eidos.registry.rules import evaluate

                try:
                    widgets.pretty_json(evaluate(cur["rules"] or [], sample) or [{"result": "no rule matched"}])
                except Exception as e:  # noqa: BLE001
                    st.error(str(e))


def _taxonomies_tab(editable: bool) -> None:
    rows = _taxonomies()
    if not rows:
        widgets.empty("No taxonomies", "Run `uv run eidos seed`.")
        return
    tax = st.selectbox("Vocabulary", sorted({r["taxonomy"] for r in rows}), key="adm_tax")
    items = [r for r in rows if r["taxonomy"] == tax]
    show_all = st.toggle("Show old versions", key="adm_tax_all")
    vis = items if show_all else [r for r in items if r["active"]]
    st.dataframe(pd.DataFrame([{"Key": r["key"], "Label": r["label"], "Parent": r["parent_key"],
                                "Description": r["description"], "Version": r["version"], "Active": r["active"],
                                "Attributes": json.dumps(r["attributes"] or {}, ensure_ascii=False)[:120]}
                               for r in vis]), hide_index=True)
    st.markdown("**Add or change an item** (saved as a new version)")
    keys = sorted({r["key"] for r in items if r["active"]})
    pick = st.selectbox("Item", ["(new item)"] + keys, key=f"adm_tax_pick_{tax}")
    cur = next((r for r in items if r["key"] == pick and r["active"]), None)
    with st.form(f"adm_tax_form_{tax}_{pick}", border=False):
        c1, c2, c3 = st.columns(3)
        k = c1.text_input("Key", cur["key"] if cur else "", disabled=cur is not None)
        label = c2.text_input("Label", cur["label"] if cur else "")
        parent = c3.text_input("Parent key", (cur or {}).get("parent_key") or "")
        desc = st.text_input("Description", (cur or {}).get("description") or "")
        attrs, err = _json_input("Attributes (JSON: synonyms, patterns…)", (cur or {}).get("attributes") or {},
                                 f"adm_tax_attr_{tax}_{pick}", 140)
        if st.form_submit_button("Save", type="primary", disabled=not editable):
            if err:
                st.error(err)
            else:
                try:
                    r = write.new_taxonomy_version(tax, (cur["key"] if cur else k).strip(), label=label.strip(),
                                                   parent_key=parent.strip() or None, description=desc.strip() or None,
                                                   attributes=attrs, actor=_actor())
                    _done(f"Saved {tax}/{k or pick} version {r['version']}")
                except ValueError as e:
                    st.error(str(e))


def _prompts_tab(editable: bool) -> None:
    rows = _prompts()
    if not rows:
        widgets.empty("No prompts configured", "Prompts are seeded by the extraction modules.")
        return
    key = st.selectbox("Prompt", sorted({r["prompt_key"] for r in rows}), key="adm_pr_key")
    vers = [r for r in rows if r["prompt_key"] == key]
    cur = _versions_table(vers, ["version", "status", "executions", "created_by", "created_at"], f"adm_pr_tbl_{key}")
    widgets.kv({"Purpose": cur["purpose"], "Stage": cur["stage"], "Domain": cur["domain"],
                "Object type": cur["object_type"], "Variables": ", ".join(map(str, cur["input_variables"] or []))})
    st.caption(f"Viewing version {cur['version']} ({cur['status']}, used by {cur['executions']} run(s)). "
               "Edits are saved as a new version; runs that already used a version keep pointing to it.")
    with st.form(f"adm_pr_form_{key}_{cur['version']}", border=False):
        system = st.text_area("System prompt", cur["system_prompt"] or "", height=180)
        user = st.text_area("User prompt template", cur["user_prompt_template"] or "", height=220)
        schema, err = _json_input("Output schema (JSON)", cur["output_schema"] or {}, f"adm_pr_schema_{cur['id']}", 200)
        status = st.radio("Save as", ["draft", "active"], horizontal=True, key=f"adm_pr_status_{cur['id']}")
        save = st.form_submit_button("Save as new version", type="primary", disabled=not editable)
    if save:
        changes = {k: v for k, v, old in (("system_prompt", system, cur["system_prompt"]),
                                          ("user_prompt_template", user, cur["user_prompt_template"]),
                                          ("output_schema", schema, cur["output_schema"])) if v != old}
        if err:
            st.error(err)
        elif not changes and status == cur["status"]:
            st.info("No changes.")
        else:
            r = write.new_prompt_version(key, changes, status=status, actor=_actor())
            _done(f"Saved {key} version {r['version']} ({status})")
    c1, c2 = st.columns(2)
    if cur["status"] != "active" and c1.button(f"Activate version {cur['version']}", disabled=not editable,
                                               key=f"adm_pr_act_{cur['id']}"):
        write.set_prompt_status(cur["id"], "active", actor=_actor())
        _done(f"{key} version {cur['version']} is active")
    if cur["status"] == "active" and c2.button(f"Retire version {cur['version']}", disabled=not editable,
                                               key=f"adm_pr_ret_{cur['id']}"):
        write.set_prompt_status(cur["id"], "retired", actor=_actor())
        _done(f"{key} version {cur['version']} retired")


def _audit_tab() -> None:
    tables = ["(all)", "model_providers", "processing_profiles", "config_rulesets", "taxonomy_types",
              "prompt_templates"]
    t = st.selectbox("Area", tables, key="adm_audit_t")
    rows = read.config_audit(300, None if t == "(all)" else t)
    if not rows:
        st.caption("No configuration changes recorded.")
        return
    df = pd.DataFrame([{"When": r["created_at"], "Area": r["table_name"], "Action": r["action"], "By": r["actor"],
                        "Row": r["row_id"]} for r in rows])
    ev = st.dataframe(df, hide_index=True, on_select="rerun", selection_mode="single-row", key="adm_audit_tbl",
                      column_config={"When": st.column_config.DatetimeColumn(format="YYYY-MM-DD HH:mm:ss")})
    sel = ev.selection.rows if ev is not None else []
    if sel:
        r = rows[sel[0]]
        c1, c2 = st.columns(2)
        with c1:
            st.caption("Before")
            widgets.pretty_json(r["before"])
        with c2:
            st.caption("After")
            widgets.pretty_json(r["after"])


def render() -> None:
    widgets.section_header("Admin · restricted", "Service connections and processing configuration. For system "
                                                 "administrators - engineers do not need this page.")
    st.warning("Restricted area. Changes affect future processing. Every change is recorded in the audit history; "
               "completed runs keep the configuration they used.", icon=":material/lock:")
    ok, err = cache.db_ok()
    if not ok:
        st.error(f"Database not reachable: {err}")
        return
    editable = _unlocked()
    if editable:
        st.text_input("Your name (recorded in the audit history)", key=ACTOR_KEY, placeholder="admin")
    tabs = st.tabs(["Services & models", "Processing profiles", "Rules", "Vocabularies", "Prompts", "Audit history"])
    with tabs[0]:
        _providers_tab(editable)
    with tabs[1]:
        _profiles_tab(editable)
    with tabs[2]:
        _rulesets_tab(editable)
    with tabs[3]:
        _taxonomies_tab(editable)
    with tabs[4]:
        _prompts_tab(editable)
    with tabs[5]:
        _audit_tab()
