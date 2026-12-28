"""Database tests run against the separate `refund_test` database.

Each service connects with its own role, exactly as it does in production.
"""

import os
from datetime import UTC, datetime

import pytest
from sqlalchemy import text

from refund_agent.app import seed as app_seed
from refund_agent.app.workflow import setup_checkpoints
from refund_agent.payments import seed as payments_seed
from world import World, migrated_engine, running_payments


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


# --- Whole-system tests: real commits, a real payments process, workers that can die ---


@pytest.fixture(scope="session")
def payments_server(payments_engine, payments_url):
    with running_payments(payments_url) as url:
        yield url


@pytest.fixture(scope="session")
def checkpoint_tables(app_engine, app_url):
    setup_checkpoints(app_url)


@pytest.fixture
def world(app_engine, payments_engine, app_url, payments_server, checkpoint_tables):
    """A freshly seeded system. Everything is committed, and wiped again afterwards."""
    now = datetime.now(UTC)
    with app_engine.begin() as conn:
        app_seed.load(conn, now)
    with payments_engine.begin() as conn:
        payments_seed.load(conn, now)
    yield World(app_engine, payments_engine, app_url, payments_server)
    with app_engine.begin() as conn:
        conn.execute(text("TRUNCATE app.customers, app.checkpoints, app.checkpoint_blobs, app.checkpoint_writes CASCADE"))
    with payments_engine.begin() as conn:
        conn.execute(text("TRUNCATE payments.charges CASCADE"))
