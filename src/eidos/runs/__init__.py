"""Background pipeline runs with pause, resume and kill (docs/WORKSPACE_CONTRACTS.md, "Agent R").

    from eidos.runs.service import create_run, pause, resume, kill, get_run, list_runs

- service:  create / pause / resume / kill, stale-worker detection, the Run read model
- worker:   `eidos run-worker RUN_ID --attempt N` (claims the run, executes the runner, final state)
- tracker:  heartbeat, current_stage, completed_stages, progress and events (used by the runner)
- snapshot: config snapshot captured at creation; registry reads it inside a worker (EIDOS_RUN_ID)
- proc:     process-group helpers (alive check, SIGTERM -> SIGKILL escalation)
"""

from eidos.pipeline.stages import RunInterrupt

__all__ = ["RunInterrupt"]
