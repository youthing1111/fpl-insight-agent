from pathlib import Path

import sqlite_vec
from sqlalchemy import Engine, event
from sqlmodel import SQLModel, create_engine

from fpl_agent.db import models  # noqa: F401  (registers tables on SQLModel.metadata)


def enable_foreign_keys(engine: Engine) -> Engine:
    """SQLite ignores FOREIGN KEY constraints unless this pragma is set per connection."""

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _record):
        dbapi_conn.execute("PRAGMA foreign_keys = ON")

    return engine


def load_sqlite_vec(engine: Engine) -> Engine:
    """Load the sqlite-vec extension (`vec0` vector tables) into every connection."""

    @event.listens_for(engine, "connect")
    def _vec(dbapi_conn, _record):
        dbapi_conn.enable_load_extension(True)
        sqlite_vec.load(dbapi_conn)
        dbapi_conn.enable_load_extension(False)

    return engine


def prepare_engine(engine: Engine) -> Engine:
    """Per-connection setup every engine needs: foreign keys on, sqlite-vec loaded."""
    return load_sqlite_vec(enable_foreign_keys(engine))


# The agent's tools run on LangGraph's worker threads (one at a time, `agent.loop._Limits`)
# with the chat's session, so connections may be used outside the thread that made them.
# `fpl ingest --all` writes from several threads: wait for SQLite's write lock (seconds).
CONNECT_ARGS = {"check_same_thread": False, "timeout": 60}


def get_engine(db_path: Path) -> Engine:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return prepare_engine(create_engine(f"sqlite:///{db_path}", connect_args=CONNECT_ARGS))


def init_db(engine: Engine) -> None:
    SQLModel.metadata.create_all(engine)
