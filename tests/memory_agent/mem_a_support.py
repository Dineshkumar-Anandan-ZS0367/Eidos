"""Helpers of tests/memory_agent (a unique module name: several test folders have a conftest)."""

from __future__ import annotations

from pathlib import Path

SEED_ROOT = Path(__file__).resolve().parents[2] / "config" / "seed"


def set_memory(**block) -> dict:
    """Merge `block` into the active generic profile's memory block; returns the previous settings."""
    from sqlalchemy import select

    from eidos.db.models import ProcessingProfile
    from eidos.db.session import session_scope

    with session_scope() as s:
        p = s.scalar(select(ProcessingProfile).where(ProcessingProfile.profile_key == "generic",
                                                     ProcessingProfile.active.is_(True))
                     .order_by(ProcessingProfile.version.desc()).limit(1))
        before = dict(p.settings or {})
        p.settings = {**before, "memory": {**(before.get("memory") or {}), **block}}
    return before


def restore_profile(before: dict) -> None:
    from sqlalchemy import select

    from eidos.db.models import ProcessingProfile
    from eidos.db.session import session_scope

    with session_scope() as s:
        p = s.scalar(select(ProcessingProfile).where(ProcessingProfile.profile_key == "generic",
                                                     ProcessingProfile.active.is_(True))
                     .order_by(ProcessingProfile.version.desc()).limit(1))
        p.settings = before
