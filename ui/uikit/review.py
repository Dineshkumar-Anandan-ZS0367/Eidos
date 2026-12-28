"""Engineer review controls. Decisions are stored as review_actions rows; original extraction is kept."""

from __future__ import annotations

import json

import pandas as pd
import streamlit as st

from eidos.ui_data import labels, read, write
from uikit import cache

ACTIONS = {"confirm": "Confirm", "reject": "Reject", "correct": "Correct", "flag": "Flag for review",
           "annotate": "Comment only"}


def review_form(target_table: str, target_id: str, correctable: dict[str, object], *, key: str) -> None:
    """correctable: field -> current value. Text fields get a text area; dict/list fields a JSON editor."""
    with st.form(f"review_{key}", border=False):
        action = st.segmented_control("Decision", list(ACTIONS), default="confirm", format_func=ACTIONS.get,
                                      key=f"rv_action_{key}")
        edits: dict[str, str] = {}
        if correctable:
            st.caption("Corrections (used only with “Correct”; the original stays visible)")
            for field, cur in correctable.items():
                if isinstance(cur, (dict, list)):
                    edits[field] = st.text_area(labels.humanize(field), json.dumps(cur, indent=1, ensure_ascii=False),
                                                height=120, key=f"rv_{field}_{key}")
                else:
                    edits[field] = st.text_input(labels.humanize(field), "" if cur is None else str(cur),
                                                 key=f"rv_{field}_{key}")
        comment = st.text_input("Comment", key=f"rv_comment_{key}", placeholder="Why? (optional)")
        submitted = st.form_submit_button("Save review", icon=":material/check:")
    if not submitted:
        return
    action = action or "annotate"
    correction = None
    if action == "correct":
        correction = {}
        for field, txt in edits.items():
            cur = correctable[field]
            if isinstance(cur, (dict, list)):
                try:
                    val = json.loads(txt) if txt.strip() else None
                except ValueError:
                    st.error(f"{labels.humanize(field)} is not valid JSON.")
                    return
            else:
                val = txt
            if val != cur and not (cur is None and val == ""):
                correction[field] = val
        if not correction:
            st.error("Change at least one value to save a correction.")
            return
    if action == "annotate" and not comment.strip():
        st.error("Write a comment.")
        return
    try:
        write.record_review(target_table, target_id, action, comment=comment, correction=correction)
    except ValueError as e:
        st.error(str(e))
        return
    cache.clear_all()
    st.toast("Review saved", icon=":material/check:")
    st.rerun()


def history(target_id: str) -> None:
    rows = read.review_history(target_id)
    if not rows:
        st.caption("No reviews yet.")
        return
    df = pd.DataFrame([{"When": r["created_at"], "Decision": ACTIONS.get(r["action"], r["action"]),
                        "By": r["actor"], "Comment": r["comment"] or "",
                        "Changed": ", ".join(f"{k}: {v}" for k, v in (r["after"] or {}).items())[:200]}
                       for r in rows])
    st.dataframe(df, hide_index=True, column_config={"When": st.column_config.DatetimeColumn(format="YYYY-MM-DD HH:mm")})
