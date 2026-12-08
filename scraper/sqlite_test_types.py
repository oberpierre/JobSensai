"""Importing this module lets SQLite create the Postgres-only column types."""

from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.ext.compiler import compiles


# SQLite has no JSONB or UUID, so create_all() fails on it without this. TEXT is
# safe because tests assert on row state, never on either type's DDL.
@compiles(JSONB, "sqlite")
@compiles(UUID, "sqlite")
def _render_as_text_on_sqlite(element, compiler, **kw) -> str:
    return "TEXT"
