import os
import tempfile

os.environ["JWT_SECRET"] = "a-secret-used-only-in-the-tests"
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{tempfile.mkdtemp()}/test.db"
os.environ["REDIS_URL"] = "redis://127.0.0.1:1/0"  # nothing listens here: Redis is treated as down
os.environ["LLM_MAX_RETRIES"] = "0"

import httpx
import pytest
from fastapi.testclient import TestClient
from openai import APITimeoutError

from app import main


@pytest.fixture
def client():
    with TestClient(main.app) as test_client:
        yield test_client


def login(client, username="user", password="User@123"):
    response = client.post("/auth/login", data={"username": username, "password": password})
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def fake_llm(monkeypatch, result):
    async def call(question):
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(main, "call_llm", call)


def test_login_success(client):
    response = client.post("/auth/login", data={"username": "user", "password": "User@123"})
    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["role"] == "user"
    assert body["access_token"]


def test_login_failure(client):
    response = client.post("/auth/login", data={"username": "user", "password": "wrong"})
    assert response.status_code == 401


def test_chat_requires_authentication(client):
    assert client.post("/chat", json={"question": "Hello"}).status_code == 401


def test_chat_works_while_redis_is_down(client, monkeypatch):
    fake_llm(monkeypatch, ("Paris", 10, 1))
    response = client.post("/chat", headers=login(client), json={"question": "Capital of France?"})
    assert response.status_code == 200
    assert response.json()["answer"] == "Paris"
    assert response.json()["usage"] == {"prompt_tokens": 10, "completion_tokens": 1}


@pytest.mark.parametrize("question, status", [("   ", 400), ("x" * 4001, 422)], ids=["blank", "too long"])
def test_bad_questions_are_refused(client, question, status):
    assert client.post("/chat", headers=login(client), json={"question": question}).status_code == status


@pytest.mark.parametrize(
    "error, status",
    [(APITimeoutError(request=httpx.Request("POST", "http://llm")), 504), (RuntimeError("down"), 502)],
)
def test_llm_errors(client, monkeypatch, error, status):
    fake_llm(monkeypatch, error)
    assert client.post("/chat", headers=login(client), json={"question": "Hi"}).status_code == status


def test_metrics_are_for_admins(client):
    assert client.get("/metrics", headers=login(client)).status_code == 403
    client.get("/no/such/page")
    response = client.get("/metrics", headers=login(client, "admin", "Admin@123"))
    assert response.status_code == 200
    assert 'path="unmatched"' in response.text and "/no/such/page" not in response.text


def test_health_reports_redis_down(client):
    assert client.get("/health").json() == {
        "status": "degraded",
        "checks": {"api": "ok", "redis": "error", "database": "ok"},
    }
