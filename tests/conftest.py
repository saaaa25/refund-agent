"""Database tests run against the separate `refund_test` database.

Each service connects with its own role, exactly as it does in production.
"""

import os

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text


def alembic_config(service: str, url: str) -> Config:
    config = Config("alembic.ini", ini_section=service)
    config.attributes["url"] = url
    return config


def migrated_engine(service: str, url: str):
    # Guard: these fixtures drop every table, so never point them at real data.
    assert url.endswith("/refund_test"), "tests must use the refund_test database"
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {service} CASCADE"))
        conn.execute(text(f"CREATE SCHEMA {service}"))
    command.upgrade(alembic_config(service, url), "head")
    return engine


@pytest.fixture(scope="session")
def app_url():
    return os.environ["APP_TEST_DATABASE_URL"]


@pytest.fixture(scope="session")
def payments_url():
    return os.environ["PAYMENTS_TEST_DATABASE_URL"]


@pytest.fixture(scope="session")
def app_engine(app_url):
    engine = migrated_engine("app", app_url)
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def payments_engine(payments_url):
    engine = migrated_engine("payments", payments_url)
    yield engine
    engine.dispose()


@pytest.fixture
def app_conn(app_engine):
    """A connection whose changes are rolled back after the test."""
    with app_engine.connect() as conn:
        yield conn
        conn.rollback()


@pytest.fixture
def payments_conn(payments_engine):
    with payments_engine.connect() as conn:
        yield conn
        conn.rollback()
