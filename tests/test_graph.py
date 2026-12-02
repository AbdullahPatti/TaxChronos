from datetime import date

from pipeline import graph as g


def doc(n, **extra):
    return {"title": "Income Tax Ordinance, 2001", "section": f"Section {n}", "page": n, "content": f"text {n}",
            "amendments": [], "effective_from": date(2001, 7, 1), "effective_to": None, **extra}


def fake_llm(monkeypatch, replies, docs):
    calls = []

    def ask(prompt, schema=None, model=g.llm.FAST):
        calls.append(schema.__name__ if schema else "answer")
        reply = replies[calls[-1]]
        return reply.pop(0) if isinstance(reply, list) else reply

    def stream(prompt, model=g.llm.SMART):
        calls.append("answer")
        text = replies["answer"]
        yield from (text[i:i + 5] for i in range(0, len(text), 5))

    monkeypatch.setattr(g.llm, "ask", ask)
    monkeypatch.setattr(g.llm, "stream", stream)
    monkeypatch.setattr(g.llm, "embed", lambda texts, task=None: [[0.0] * 3 for _ in texts])
    monkeypatch.setattr(g.store, "search", lambda query, embedding, as_of=None: docs)
    return calls


def route(intent="factual", reply=""):
    return g.Route(intent=intent, language="english", search_query="income tax rate", reply=reply)


def test_chitchat_skips_retrieval(monkeypatch):
    calls = fake_llm(monkeypatch, {"Route": route("chitchat", "Hi! Ask me about tax.")}, [])
    result = g.answer("hello")
    assert result["response"]["answer"] == "Hi! Ask me about tax."
    assert calls == ["Route"]


def test_relevant_docs_are_cited(monkeypatch):
    docs = [doc(1), doc(2), doc(3)]
    calls = fake_llm(monkeypatch, {
        "Route": route(),
        "Grades": g.Grades(relevant=[3], ambiguous=[1]),
        "answer": "The rate is 1% [1], see also [2] and [9].",
    }, docs)
    response = g.answer("what is the rate?", as_of=date(2021, 1, 1))["response"]
    assert calls == ["Route", "Grades", "answer"]
    assert [c["section"] for c in response["citations"]] == ["Section 3", "Section 1"]
    assert response["as_of"] == "2021-01-01"


def test_rewrites_once_then_gives_up(monkeypatch):
    calls = fake_llm(monkeypatch, {
        "Route": route(),
        "Grades": g.Grades(relevant=[], ambiguous=[]),
        "Rewrite": g.Rewrite(search_query="First Schedule rates"),
    }, [doc(1)])
    response = g.answer("obscure question")["response"]
    assert calls == ["Route", "Grades", "Rewrite", "Grades"]
    assert response["answer"] == g.prompts.NOT_FOUND and response["citations"] == []


def test_ambiguous_only_still_answers_after_rewrite(monkeypatch):
    calls = fake_llm(monkeypatch, {
        "Route": route(),
        "Grades": [g.Grades(relevant=[], ambiguous=[]), g.Grades(relevant=[], ambiguous=[1])],
        "Rewrite": g.Rewrite(search_query="First Schedule rates"),
        "answer": "Partly covered [1].",
    }, [doc(1)])
    response = g.answer("question")["response"]
    assert calls == ["Route", "Grades", "Rewrite", "Grades", "answer"]
    assert len(response["citations"]) == 1


def test_answer_is_streamed_as_tokens(monkeypatch):
    fake_llm(monkeypatch, {"Route": route(), "Grades": g.Grades(relevant=[1], ambiguous=[]), "answer": "The rate is 1% [1]."}, [doc(1)])
    parts = list(g.graph.stream({"question": "rate?"}, stream_mode=["updates", "custom"]))
    tokens = [chunk["token"] for mode, chunk in parts if mode == "custom"]
    assert len(tokens) > 1 and "".join(tokens) == "The rate is 1% [1]."
    assert parts[-1][0] == "updates" and parts[-1][1]["generate"]["response"]["answer"] == "The rate is 1% [1]."
