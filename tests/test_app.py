import os
from types import SimpleNamespace as NS

import pytest
from dotenv import load_dotenv

# Use a separate test database. This must run before the app is imported.
load_dotenv()
base_url = os.environ["DATABASE_URL"].rsplit("/", 1)[0]
os.environ["DATABASE_URL"] = base_url + "/chatapp_test"
os.environ["APP_API_KEY"] = "test-key"
os.environ["GROQ_API_KEY"] = "fake-key"

from fastapi.testclient import TestClient

from app.main import app
from app import chat
from app.database import SessionLocal
from app.models import ChatSession, Message

client = TestClient(app)
HEADERS = {"x-api-key": "test-key"}
calls = []


def fake_create(**kwargs):
    calls.append(kwargs["messages"])
    usage = NS(prompt_tokens=10, completion_tokens=5)
    return [
        NS(choices=[NS(delta=NS(content="Hello "))], usage=None),
        NS(choices=[NS(delta=NS(content="there"))], usage=None),
        NS(choices=[], usage=usage),
    ]


@pytest.fixture(autouse=True)
def clean_database(monkeypatch):
    with SessionLocal() as db:
        for model in (chat.RateLog, chat.UsageLog, Message, ChatSession):
            db.query(model).delete()
        db.commit()
    calls.clear()
    monkeypatch.setattr(chat.client.chat.completions, "create", fake_create)


def new_session():
    return client.post("/sessions", headers=HEADERS).json()["session_id"]


def send(session_id, text="Hi"):
    return client.post(
        "/sessions/" + session_id + "/chat",
        headers=HEADERS,
        json={"message": text},
    )


def messages_of(session_id):
    url = "/sessions/" + session_id + "/messages"
    return client.get(url, headers=HEADERS).json()["messages"]


def test_auth():
    assert client.post("/sessions", headers={"x-api-key": "wrong"}).status_code == 401
    assert client.get("/", headers=HEADERS).status_code == 200


def test_mocked_streaming_reply_is_saved():
    session_id = new_session()
    response = send(session_id)
    assert response.text == "Hello there"
    saved = messages_of(session_id)
    assert [m["role"] for m in saved] == ["user", "assistant"]
    assert [m["tokens"] for m in saved] == [10, 5]


def test_session_isolation():
    first, second = new_session(), new_session()
    send(first, "My name is Kumar")
    send(second, "What is my name?")
    assert "Kumar" not in str(calls[-1])
    assert "Kumar" not in str(messages_of(second))


def test_rate_limit():
    session_id = new_session()
    for _ in range(20):
        assert send(session_id).status_code == 200
    response = send(session_id)
    assert response.status_code == 429
    assert response.json() == {"detail": "Rate limit exceeded"}
    assert int(response.headers["Retry-After"]) > 0


def test_llm_error_gives_friendly_message(monkeypatch):
    def broken(**kwargs):
        raise ValueError("LLM is down")

    monkeypatch.setattr(chat.client.chat.completions, "create", broken)
    assert "Sorry" in send(new_session()).text


def test_usage_list_and_delete():
    session_id = new_session()
    send(session_id)
    url = "/sessions/" + session_id
    usage = client.get(url + "/usage", headers=HEADERS).json()
    assert usage["output_tokens"] == 5
    assert client.get("/usage", headers=HEADERS).json()["requests"] == 1
    assert len(client.get("/sessions", headers=HEADERS).json()) == 1
    assert client.delete(url, headers=HEADERS).status_code == 200
    assert client.delete(url, headers=HEADERS).status_code == 404
    assert client.get(url + "/messages", headers=HEADERS).status_code == 404
    assert send(session_id).status_code == 404