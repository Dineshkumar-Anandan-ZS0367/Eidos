"""UI tests: isolated PostgreSQL schemas inside eidos_test (ui_test = synthetic data, ui_empty = empty DB),
a tmp storage root with generated PNGs, and a tmp log dir. Never touches real documents or remote endpoints."""

from __future__ import annotations

import os
import shutil
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
UI_DIR = ROOT / "ui"
EXPORT_TESTS = str(ROOT / "tests" / "export")  # shared synthetic graph builder (graph_synth)
if EXPORT_TESTS not in sys.path:
    sys.path.append(EXPORT_TESTS)
BASE_URL = os.environ.get("EIDOS_TEST_DATABASE_URL", "postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test")
SCHEMA_DATA, SCHEMA_EMPTY = "ui_test", "ui_empty"


def schema_url(schema: str) -> str:
    sep = "&" if "?" in BASE_URL else "?"
    # ONLY the test schema on the search_path: with `public` visible, create_all would see the shared tables
    # and skip creating ours, and the tests would read/write the shared public schema.
    return f"{BASE_URL}{sep}options=-csearch_path%3D{schema}"


def _clear_caches() -> None:
    from eidos import storage
    from eidos.db import session
    from eidos.settings import get_settings

    get_settings.cache_clear()
    session.get_engine.cache_clear()
    session._factory.cache_clear()
    storage._default = None
    import streamlit as st

    st.cache_data.clear()
    st.cache_resource.clear()


def use_schema(schema: str) -> None:
    os.environ["EIDOS_DATABASE_URL"] = schema_url(schema)
    _clear_caches()


def _reset_schema(schema: str) -> None:
    from sqlalchemy import create_engine, text

    eng = create_engine(BASE_URL)
    with eng.begin() as c:
        c.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        c.execute(text(f"CREATE SCHEMA {schema}"))
    eng.dispose()


def _drop_schema(schema: str) -> None:
    from sqlalchemy import create_engine, text

    eng = create_engine(BASE_URL)
    with eng.begin() as c:
        c.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
    eng.dispose()


def _create_tables(schema: str) -> None:
    """Tables from the models inside the isolated schema (init_db's trigram/FTS indexes need the public-schema
    extensions and are not used by the UI read model). Refuses to continue unless everything lands in `schema`."""
    from sqlalchemy import text

    from eidos.db.models import Base
    from eidos.db.session import get_engine
    from eidos.graph.sql import INDEX_DDL, VIEW_DDL

    eng = get_engine()
    with eng.connect() as c:
        assert c.execute(text("SELECT current_schema()")).scalar() == schema
    Base.metadata.create_all(eng)
    with eng.begin() as c:  # the unified graph view (graph_edges_all) inside the isolated schema
        for ddl in INDEX_DDL:
            c.execute(text(ddl))
        c.execute(text(VIEW_DDL))
    with eng.connect() as c:
        n = c.execute(text("SELECT count(*) FROM information_schema.tables WHERE table_schema = :s"),
                      {"s": schema}).scalar()
        where = c.execute(text("SELECT table_schema FROM information_schema.tables WHERE table_name = 'documents' "
                               "AND table_schema = current_schema()")).scalar()
    assert n >= len(Base.metadata.tables) and where == schema, "test tables are not isolated - aborting"


def _seed(tmp: Path) -> None:
    """Foundation seeds (top-level config/seed/*.yaml only - other agents' subfolders may be mid-edit) plus a small
    test seed (ruleset, taxonomy, prompt) so admin pages have something to show."""
    from eidos.registry import load_seed

    d = tmp / "seed"
    d.mkdir(parents=True, exist_ok=True)
    for f in (ROOT / "config" / "seed").glob("*.yaml"):
        shutil.copy(f, d / f.name)
    # foundation edge taxonomy (add_edge) + the graph-UI / export settings (ui_graph_defaults)
    shutil.copy(ROOT / "config" / "seed" / "graph" / "edges.yaml", d / "edges.yaml")
    shutil.copy(ROOT / "config" / "seed" / "query" / "export.yaml", d / "export.yaml")
    (d / "ui_test.yaml").write_text("""
taxonomies:
  page_family:
    - {key: drawing, label: Drawing}
    - {key: datasheet, label: Datasheet}
rulesets:
  - ruleset_key: ui_test_rules
    description: test rules
    rules:
      - {id: r1, when: {field: page_family, in: [drawing]}, then: {reader: drawing}, stop: true}
prompts:
  - prompt_key: ui_test_prompt
    name: Test prompt
    stage: vlm_diagrams
    system_prompt: You read diagrams.
    user_prompt_template: "Read {region_label}"
    output_schema: {type: object}
    input_variables: [region_label]
""")
    load_seed(d)


@pytest.fixture(scope="session")
def env_setup(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("eidos_ui")
    os.environ["EIDOS_STORAGE_ROOT"] = str(tmp / "store")
    os.environ["EIDOS_UI_LOG_DIR"] = str(tmp / "logs")
    os.environ.pop("EIDOS_UI_ADMIN_PASSWORD", None)
    if str(UI_DIR) not in sys.path:
        sys.path.insert(0, str(UI_DIR))
    yield tmp


@pytest.fixture(scope="session")
def synthetic(env_setup):
    """Schema ui_test with seeded config + one synthetic document version."""
    _reset_schema(SCHEMA_DATA)
    use_schema(SCHEMA_DATA)
    _create_tables(SCHEMA_DATA)
    _seed(env_setup)
    from ui_synthetic import build, build_graph

    ids = build()
    ids["graph"] = build_graph()
    yield ids
    _clear_caches()
    _drop_schema(SCHEMA_DATA)


@pytest.fixture()
def data_db(synthetic):
    use_schema(SCHEMA_DATA)
    return synthetic


@pytest.fixture(scope="session")
def _empty_schema(env_setup):
    _reset_schema(SCHEMA_EMPTY)
    use_schema(SCHEMA_EMPTY)
    _create_tables(SCHEMA_EMPTY)
    yield
    _clear_caches()
    _drop_schema(SCHEMA_EMPTY)


@pytest.fixture()
def empty_db(_empty_schema):
    use_schema(SCHEMA_EMPTY)
    yield
    # leave caches clean for the next test
    _clear_caches()


def new_id() -> uuid.UUID:
    return uuid.uuid4()
