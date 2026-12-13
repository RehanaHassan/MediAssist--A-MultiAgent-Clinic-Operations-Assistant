from sqlalchemy import text


def test_health_returns_ok(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["database"] == "ok"


def test_app_uses_temporary_database(client, settings, db_session):
    client.get("/health")

    assert settings.database_path.exists()
    assert db_session.execute(text("SELECT 1")).scalar_one() == 1


def test_cors_allows_vite_dev_origin(client):
    response = client.get("/health", headers={"Origin": "http://localhost:5173"})

    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_responses_carry_request_id(client):
    response = client.get("/health", headers={"x-request-id": "abc123"})

    assert response.headers["x-request-id"] == "abc123"

