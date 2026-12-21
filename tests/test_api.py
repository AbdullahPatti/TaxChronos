import json
from datetime import date

import pytest
from fastapi.testclient import TestClient
from google.genai import errors

from api import main
from pipeline import llm, store

ANSWER = {"answer": "Tax is 1% [1].", "citations": [{"n": 1, "section": "154A"}], "as_of": "2026-11-30", "language": "english"}


class FakeGraph:
    def __init__(self, fail=False):
        self.fail, self.calls = fail, []
        self.error = fail if isinstance(fail, Exception) else RuntimeError("model down")

    def stream(self, state, stream_mode):
        self.calls.append(state)
        yield "updates", {"route": {"query": "income tax rate"}}
        if self.fail:
            raise self.error
        yield "custom", {"token": "Tax is "}
        yield "custom", {"token": "1% [1]."}
        yield "updates", {"generate": {"response": ANSWER}}

    def invoke(self, state):
        self.calls.append(state)
        if self.fail:
            raise self.error
        return {"response": ANSWER, "query": "income tax rate"}


@pytest.fixture
def client(monkeypatch):
    main.recent.clear()
    main.answers.clear()
    monkeypatch.setattr(main, "graph", FakeGraph())
    return TestClient(main.app)


def events(text):
    out = []
    for raw in text.strip().split("\n\n"):
        name, data = raw.split("\n")
        out.append((name.removeprefix("event: "), data.removeprefix("data: ")))
    return out


def test_index_serves_ui(client):
    response = client.get("/")
    assert response.status_code == 200 and "<html" in response.text.lower()
    for asset in ("styles.css", "app.js", "fonts/gazpacho-regular.otf"):
        assert client.get(f"/static/{asset}").status_code == 200


def test_health_ok_even_when_database_down(client, monkeypatch):
    def down():
        raise OSError("no route")

    monkeypatch.setattr(store, "ping", down)
    assert client.get("/health").json() == {"ok": True}


def test_health_db_ok(client, monkeypatch):
    monkeypatch.setattr(store, "ping", lambda: None)
    assert client.get("/health/db").json() == {"ok": True, "database": "ok"}


def test_health_db_reports_database_down(client, monkeypatch):
    def down():
        raise OSError("no route")

    monkeypatch.setattr(store, "ping", down)
    response = client.get("/health/db")
    assert response.status_code == 503 and response.json()["ok"] is False


@pytest.mark.parametrize("path", ["/health", "/health/db"])
def test_health_answers_head(client, monkeypatch, path):
    """UptimeRobot's free plan sends HEAD, never GET."""
    monkeypatch.setattr(store, "ping", lambda: None)
    assert client.head(path).status_code == 200


def test_sources(client, monkeypatch):
    rows = [{"source": "ITO_2001", "title": "Income Tax Ordinance, 2001", "chunks": 10, "current": 7, "effective_from": date(2001, 7, 1)}]
    monkeypatch.setattr(store, "sources", lambda: rows)
    assert client.get("/sources").json() == [{**rows[0], "superseded": 3, "effective_from": "2001-07-01"}]


def test_chat_streams_steps_then_answer(client):
    response = client.post("/chat", json={"question": "tax on freelancers?", "as_of": "2021-01-15"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    names = [name for name, _ in events(response.text)]
    assert names == ["step", "token", "token", "step", "answer"]
    tokens = [json.loads(data)["text"] for name, data in events(response.text) if name == "token"]
    assert "".join(tokens) == "Tax is 1% [1]."
    assert main.graph.calls == [{"question": "tax on freelancers?", "as_of": date(2021, 1, 15)}]


def test_chat_reports_error_event(client, monkeypatch):
    monkeypatch.setattr(main, "graph", FakeGraph(fail=True))
    names = [name for name, _ in events(client.post("/chat", json={"question": "hello there"}).text)]
    assert names == ["step", "error"]


def test_ask_returns_json(client):
    body = client.post("/ask", json={"question": "  tax on freelancers?  "}).json()
    assert body == {**ANSWER, "query": "income tax rate"}
    assert main.graph.calls[0]["question"] == "tax on freelancers?"


def test_ask_failure_is_502(client, monkeypatch):
    monkeypatch.setattr(main, "graph", FakeGraph(fail=True))
    assert client.post("/ask", json={"question": "tax?"}).status_code == 502


@pytest.mark.parametrize("body", [{"question": " "}, {"question": "x" * 1001}, {"question": "tax?", "as_of": "1990-01-01"}, {"question": "tax?", "as_of": "2999-01-01"}, {}])
def test_rejects_bad_input(client, body):
    assert client.post("/ask", json=body).status_code == 422


def test_rate_limit(client, monkeypatch):
    monkeypatch.setattr(main, "REQUESTS_PER_MINUTE", 2)
    codes = [client.post("/ask", json={"question": f"tax {n}?"}).status_code for n in range(3)]
    assert codes == [200, 200, 429]


@pytest.mark.parametrize("on_vercel, last", [(True, 200), (False, 429)])
def test_rate_limit_counts_each_visitor_on_vercel(client, monkeypatch, on_vercel, last):
    """Behind Vercel's proxy visitors are told apart by its header; elsewhere the header is not trusted."""
    monkeypatch.setattr(main, "REQUESTS_PER_MINUTE", 1)
    monkeypatch.setenv("VERCEL", "1") if on_vercel else monkeypatch.delenv("VERCEL", raising=False)
    codes = [client.post("/ask", json={"question": f"tax {ip}?"}, headers={"x-vercel-forwarded-for": ip}).status_code
             for ip in ("1.1.1.1", "2.2.2.2")]
    assert codes == [200, last]


def test_repeated_question_is_answered_from_cache(client):
    first = client.post("/ask", json={"question": "Tax on   freelancers?"}).json()
    names = [name for name, _ in events(client.post("/chat", json={"question": "tax on freelancers?"}).text)]
    assert names == ["step", "answer"]
    assert client.post("/ask", json={"question": "TAX ON FREELANCERS?"}).json() == first
    assert len(main.graph.calls) == 1


def test_cache_respects_as_of(client):
    client.post("/ask", json={"question": "tax?"})
    client.post("/ask", json={"question": "tax?", "as_of": "2021-01-15"})
    assert len(main.graph.calls) == 2


def test_answers_without_citations_are_not_cached(client, monkeypatch):
    graph = FakeGraph()
    graph.invoke = lambda state: graph.calls.append(state) or {"response": {**ANSWER, "citations": []}}
    monkeypatch.setattr(main, "graph", graph)
    client.post("/ask", json={"question": "hello"})
    client.post("/ask", json={"question": "hello"})
    assert len(graph.calls) == 2


def test_provider_failures_get_a_clear_message(client, monkeypatch):
    quota = errors.ClientError(429, {"error": {"code": 429, "message": "x", "status": "RESOURCE_EXHAUSTED"}}, None)
    monkeypatch.setattr(main, "graph", FakeGraph(fail=quota))
    response = client.post("/ask", json={"question": "tax?"})
    assert response.status_code == 502 and response.json()["detail"] == llm.QUOTA
    busy = errors.ServerError(503, {"error": {"code": 503, "message": "x", "status": "UNAVAILABLE"}}, None)
    monkeypatch.setattr(main, "graph", FakeGraph(fail=busy))
    error = events(client.post("/chat", json={"question": "tax now?"}).text)[-1]
    assert error == ("error", json.dumps({"message": llm.BUSY}))
