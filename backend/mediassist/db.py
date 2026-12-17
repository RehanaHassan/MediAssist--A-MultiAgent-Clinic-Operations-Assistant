"""Database engine, schema creation and sessions."""

from collections.abc import Iterator

from fastapi import Request
from sqlalchemy import Engine, create_engine, event, inspect
from sqlalchemy.orm import Session, sessionmaker


def build_engine(database_url: str) -> Engine:
    engine = create_engine(database_url, connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):  # pragma: no cover - trivial
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


def init_db(engine: Engine) -> None:
    """Create any missing tables, then add any missing nullable columns.

    The schema comes from the models; there are no migrations yet. A database made
    before a ticket added a nullable column (e.g. users.name in MA-12) gets that
    column added, empty, so an existing demo database keeps working."""
    from mediassist import models  # noqa: F401 - registers every model on Base.metadata

    models.Base.metadata.create_all(engine)
    _add_missing_columns(engine, models.Base.metadata)


def _add_missing_columns(engine: Engine, metadata) -> None:
    inspector = inspect(engine)
    with engine.begin() as connection:
        for table in metadata.sorted_tables:
            existing = {column["name"] for column in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name in existing:
                    continue
                if not column.nullable:
                    raise RuntimeError(
                        f"{table.name}.{column.name} is new and NOT NULL: recreate the database "
                        "(python -m mediassist.setup --reset)"
                    )
                kind = column.type.compile(engine.dialect)
                connection.exec_driver_sql(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {kind}')
                for index in table.indexes:
                    if [c.name for c in index.columns] == [column.name]:
                        index.create(connection, checkfirst=True)


def build_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_session(request: Request) -> Iterator[Session]:
    """FastAPI dependency: one session per request."""
    session = request.app.state.session_factory()
    try:
        yield session
    finally:
        session.close()
