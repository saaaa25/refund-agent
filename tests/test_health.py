import pytest
from fastapi.testclient import TestClient

from refund_agent.app.api import app
from refund_agent.payments.api import app as payments_app


@pytest.mark.parametrize(
    ("service", "url_fixture"), [(app, "app_url"), (payments_app, "payments_url")]
)
def test_health_reaches_the_database(service, url_fixture, request, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", request.getfixturevalue(url_fixture))
    with TestClient(service) as client:
        assert client.get("/health").json() == {"status": "ok"}
