"""Background (Evidence RAG add-on) stages: excluded from full / retry / the default run, run by preset
`evidence`, never change version.status."""

from __future__ import annotations

import pytest

from eidos.pipeline import stages as st
from eidos.runs.service import RunConflict, resolve_stages


@pytest.fixture
def bg_stage():
    calls = []

    @st.stage("zz_bg_probe", order=999, label="Background probe", background=True)
    def _run(ctx):
        calls.append(ctx.stage_name)
        return st.StageResult(ok=True, counts={"x": 1}, failed_pages=[3])

    yield calls
    st._REGISTRY.pop("zz_bg_probe", None)


def test_presets_split_processing_and_background(bg_stage):
    _p, full, _f = resolve_stages("full", None, False)
    assert "zz_bg_probe" not in full and "index" in full
    _p, retry, force = resolve_stages("retry", None, False)
    assert "zz_bg_probe" not in retry and force
    p, ev, _f = resolve_stages("evidence", None, False)
    assert p == "evidence" and "zz_bg_probe" in ev and "index" not in ev
    assert all(d.background for d in st.registered_stages() if d.name in ev)
    _p, custom, _f = resolve_stages(None, ["zz_bg_probe"], False)  # explicit names still allowed
    assert custom == ["zz_bg_probe"]


def test_evidence_preset_without_background_stages(monkeypatch):
    real = st.registered_stages
    monkeypatch.setattr(st, "registered_stages", lambda: [d for d in real() if not d.background])
    with pytest.raises(RunConflict):
        resolve_stages("evidence", None, False)
