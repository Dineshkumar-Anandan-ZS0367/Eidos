from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from eidos.settings import get_settings


@lru_cache
def get_engine(url: str | None = None) -> Engine:
    return create_engine(url or get_settings().database_url, pool_size=20, max_overflow=20, pool_pre_ping=True)


@lru_cache
def _factory(url: str | None = None) -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(url), expire_on_commit=False)


@contextmanager
def session_scope(url: str | None = None) -> Iterator[Session]:
    """Transactional scope: commit on success, rollback on error."""
    s = _factory(url)()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def _add_missing_columns(eng: Engine) -> list[str]:
    """ALTER TABLE ... ADD COLUMN IF NOT EXISTS for model columns missing in an existing DB (create_all never
    alters tables). NOT NULL columns without a server default are added as nullable. Returns what was added."""
    from sqlalchemy import inspect

    from eidos.db.models import Base

    insp = inspect(eng)
    existing_tables = set(insp.get_table_names())
    added: list[str] = []
    with eng.begin() as c:
        for table in Base.metadata.tables.values():
            if table.name not in existing_tables:
                continue
            have = {col["name"] for col in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in have:
                    continue
                ddl = f'ALTER TABLE {table.name} ADD COLUMN IF NOT EXISTS "{col.name}" ' \
                      f"{col.type.compile(dialect=eng.dialect)}"
                sd = col.server_default
                if sd is not None:
                    arg = sd.arg
                    ddl += (" DEFAULT '" + arg.replace("'", "''") + "'") if isinstance(arg, str) \
                        else f" DEFAULT {arg.compile(dialect=eng.dialect)}"
                if not col.nullable and sd is not None:
                    ddl += " NOT NULL"
                for fk in col.foreign_keys:
                    ref = fk.column
                    ddl += f" REFERENCES {ref.table.name}({ref.name})"
                    if fk.ondelete:
                        ddl += f" ON DELETE {fk.ondelete}"
                c.execute(text(ddl))
                if col.index or col.foreign_keys:
                    c.execute(text(f"CREATE INDEX IF NOT EXISTS ix_{table.name}_{col.name} "
                                   f'ON {table.name} ("{col.name}")'))
                added.append(f"{table.name}.{col.name}")
    return added


def init_db(url: str | None = None) -> list[str]:
    """Create extensions + all tables, add columns that newer code expects, search indexes and the graph view.
    Safe to repeat (this is also `eidos db-migrate`). Returns the list of columns that were added."""
    from eidos.db.models import Base
    from eidos.graph.sql import INDEX_DDL, VIEW_DDL

    eng = get_engine(url)
    with eng.begin() as c:
        c.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        c.execute(text("CREATE EXTENSION IF NOT EXISTS unaccent"))
    Base.metadata.create_all(eng)
    added = _add_missing_columns(eng)
    with eng.begin() as c:  # search helpers used by query layer
        c.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_io_fts ON information_objects "
            "USING gin (to_tsvector('simple', coalesce(title,'') || ' ' || coalesce(content_text,'')))"
        ))
        c.execute(text("CREATE INDEX IF NOT EXISTS ix_io_trgm ON information_objects "
                       "USING gin (normalized_text gin_trgm_ops)"))
        c.execute(text("CREATE INDEX IF NOT EXISTS ix_toc_title_trgm ON toc_nodes "
                       "USING gin (title_normalized gin_trgm_ops)"))
        c.execute(text("CREATE INDEX IF NOT EXISTS ix_page_fts ON pages "
                       "USING gin (to_tsvector('simple', coalesce(full_text,'')))"))
        c.execute(text("CREATE INDEX IF NOT EXISTS ix_entity_ident_trgm ON entities "
                       "USING gin (canonical_identifier gin_trgm_ops)"))
        for ddl in INDEX_DDL:
            c.execute(text(ddl))
        c.execute(text(VIEW_DDL))  # CREATE OR REPLACE: safe while other sessions use the view
    return added
