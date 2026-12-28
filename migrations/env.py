import importlib
import os

from alembic import context
from sqlalchemy import create_engine

config = context.config
# The section name (`alembic -n app`) is also the schema and package name.
service = config.config_ini_section
metadata = importlib.import_module(f"refund_agent.{service}.models").Base.metadata

# Each role's name equals its schema, so PostgreSQL would treat that schema as the default and
# Alembic would report its tables without a schema name. Pinning the path avoids that.
engine = create_engine(
    config.attributes.get("url") or os.environ["DATABASE_URL"],
    connect_args={"options": "-c search_path=public"},
)


def include_name(name, type_, parents):
    if type_ == "schema":
        return name == service
    # LangGraph creates and migrates its own checkpoint tables.
    return not (type_ == "table" and name.startswith("checkpoint"))


with engine.connect() as connection:
    context.configure(
        connection=connection,
        target_metadata=metadata,
        version_table_schema=service,
        include_schemas=True,
        include_name=include_name,
    )
    with context.begin_transaction():
        context.run_migrations()
engine.dispose()
