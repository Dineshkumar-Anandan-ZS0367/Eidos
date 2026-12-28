"""Fixtures for row x column applicability (eidos.copilot.applicability): own test database eidos_test_cop_app (see cop_sem_env)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1] / "copilot_semantics"
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))

from cop_sem_env import Env

ENV = Env("eidos_test_cop_app")


@pytest.fixture(scope="session")
def db():
    ENV.setup()
    yield
    ENV.teardown()


@pytest.fixture(autouse=True)
def _env(db, monkeypatch):
    ENV.per_test(monkeypatch)
    yield
