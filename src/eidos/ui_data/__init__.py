"""Read model + small write helpers for the Streamlit UI.

Pure Python (no Streamlit import) so it can be unit-tested; the UI layer (ui/uikit) adds caching.
Modules:
  labels   engineer-facing wording for statuses, verification, stages
  read     SQLAlchemy read queries returning plain dicts / pandas DataFrames
  write    review actions (human corrections) and versioned config edits (+ ConfigAudit)
  overlay  bounding-box rendering on page images (PIL), crops, zoom windows
  graph    local entity neighbourhood -> Graphviz DOT
  jobs     background pipeline subprocesses with log files under data/logs
  answer   tolerant normalisation of eidos.query.ask() results for display
"""
