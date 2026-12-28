"""Database tests run against the separate `refund_test` database.

Each service connects with its own role, exactly as it does in production.
"""

import os
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime

import httpx2
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from refund_agent.app import seed as app_seed
from refund_agent.app.workflow import setup_checkpoints
from refund_agent.payments import seed as payments_seed
from world import World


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


# --- Whole-system tests: real commits, a real payments process, workers that can die ---


@pytest.fixture(scope="session")
def payments_server(payments_engine, payments_url):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "refund_agent.payments.api:app", "--port", str(port), "--log-level", "warning"],
        env=os.environ | {"DATABASE_URL": payments_url},
    )
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            httpx2.get(f"{url}/health").raise_for_status()
            break
        except httpx2.HTTPError:
            time.sleep(0.05)
    else:
        server.kill()
        raise RuntimeError("the payments service did not start")
    yield url
    server.terminate()
    server.wait(timeout=10)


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
