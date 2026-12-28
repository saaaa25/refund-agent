import os
from collections.abc import Iterator

from sqlalchemy import Engine, create_engine

# Constraint names are fixed so that migrations and error messages stay predictable.
NAMING = {
    "pk": "pk_%(table_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
}


def open_engine(url: str) -> Engine:
    # hide_parameters keeps customer text out of error messages and logs.
    return create_engine(url, pool_pre_ping=True, hide_parameters=True)


def get_engine() -> Iterator[Engine]:
    """FastAPI lifespan dependency: one connection pool per service process."""
    engine = open_engine(os.environ["DATABASE_URL"])
    yield engine
    engine.dispose()
