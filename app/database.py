from threading import RLock
from pathlib import Path

from sqlalchemy import Column, Integer, MetaData, String, Table, Text, create_engine, inspect, make_url, text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool

from app.config import settings

metadata = MetaData()
app_state = Table(
    "app_state",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("payload", Text, nullable=False),
)
audit_logs = Table(
    "audit_logs",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("actor_founder", String(320), nullable=False),
    Column("actor_name", String(320), nullable=False, default=""),
    Column("action", String(80), nullable=False),
    Column("entity_type", String(80), nullable=False),
    Column("entity_id", String(120), nullable=False),
    Column("timestamp", String(40), nullable=False),
    Column("details", Text, nullable=False),
)

_engines: dict[str, Engine] = {}
_engine_lock = RLock()


def get_engine() -> Engine:
    url = settings.database_url
    with _engine_lock:
        engine = _engines.get(url)
        if engine is None:
            normalized_url = url
            if url.startswith("postgres://"):
                normalized_url = "postgresql+psycopg://" + url.removeprefix("postgres://")
            elif url.startswith("postgresql://"):
                normalized_url = "postgresql+psycopg://" + url.removeprefix("postgresql://")
            parsed_url = make_url(normalized_url)
            if (
                parsed_url.get_backend_name() == "sqlite"
                and parsed_url.database not in (None, "", ":memory:")
                and not parsed_url.database.startswith("file:")
            ):
                Path(parsed_url.database).expanduser().parent.mkdir(parents=True, exist_ok=True)
            is_memory_sqlite = normalized_url in {"sqlite://", "sqlite:///:memory:"}
            connect_args = {"check_same_thread": False, "timeout": 30} if normalized_url.startswith("sqlite") else {}
            engine_options = {"pool_pre_ping": True, "connect_args": connect_args}
            if is_memory_sqlite:
                engine_options["poolclass"] = StaticPool
            engine = create_engine(normalized_url, **engine_options)
            # SQLAlchemy Core metadata is the schema source for this snapshot store.
            metadata.create_all(engine)
            audit_columns = {column["name"] for column in inspect(engine).get_columns("audit_logs")}
            if "actor_name" not in audit_columns:
                try:
                    with engine.begin() as connection:
                        connection.execute(text("ALTER TABLE audit_logs ADD COLUMN actor_name VARCHAR(320) NOT NULL DEFAULT ''"))
                except Exception:
                    # Multiple workers may inspect the old schema at startup.
                    # A raced migration is safe only when the column is now present.
                    if "actor_name" not in {column["name"] for column in inspect(engine).get_columns("audit_logs")}:
                        raise
            _engines[url] = engine
        return engine


def dispose_engine(url: str) -> None:
    with _engine_lock:
        engine = _engines.pop(url, None)
        if engine is not None:
            engine.dispose()
