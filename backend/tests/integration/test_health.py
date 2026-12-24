"""T1: /health reports the database state."""

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.main import create_app

pytestmark = pytest.mark.integration


def test_health_ok_with_database():
    url = get_settings().test_database_url
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")
    # No feed reads: this must not call the TMS behind TMS_API_KEY.
    with TestClient(create_app(Settings(database_url=url, intake_enabled=False, pacer_enabled=False))) as client:
        r = client.get("/health")
    if r.status_code == 503:
        pytest.skip("Postgres not reachable; run docker compose up -d postgres")
    assert r.status_code == 200 and r.json() == {"status": "ok", "db": "ok"}


def test_health_503_when_database_is_down():
    # Nothing listens on port 1, so the connection is refused straight away.
    settings = Settings(database_url="postgresql+asyncpg://x:y@127.0.0.1:1/none", intake_enabled=False)
    with TestClient(create_app(settings)) as client:
        r = client.get("/health")
    assert r.status_code == 503 and r.json()["db"] == "unreachable"
