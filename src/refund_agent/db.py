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


def get_engine() -> Iterator[Engine]:
    """FastAPI lifespan dependency: one connection pool per service process."""
    engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    yield engine
    engine.dispose()
