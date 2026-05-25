"""SQLAlchemy engine for execution telemetry — reuses data/trading.db."""
from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine, event as sa_event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from src.execution.reliability.sqlite import SQLITE_BUSY_TIMEOUT_MS

_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "trading.db"

_ENGINE = create_engine(
    f"sqlite:///{_DB_PATH}",
    connect_args={"check_same_thread": False, "timeout": 10},
    echo=False,
    pool_pre_ping=True,
)


@sa_event.listens_for(_ENGINE, "connect")
def _set_pragmas(dbapi_conn, _record) -> None:
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
    cur.execute("PRAGMA cache_size=-8000")  # 8MB page cache
    cur.close()


SessionLocal = sessionmaker(bind=_ENGINE, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


def get_engine():
    return _ENGINE


def init_tables() -> None:
    """Create all telemetry tables (idempotent, safe to call on every startup)."""
    import src.execution.telemetry.models  # noqa: F401 — registers ORM models
    Base.metadata.create_all(_ENGINE)
