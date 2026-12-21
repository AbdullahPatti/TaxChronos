import json
import logging
import os
import time
from collections import OrderedDict, defaultdict, deque
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from pipeline import llm, store
from pipeline.graph import graph

REQUESTS_PER_MINUTE = int(os.getenv("REQUESTS_PER_MINUTE", "10"))
EARLIEST = date(2001, 7, 1)
UI = Path(__file__).resolve().parent.parent / "frontend" / "index.html"

CACHE_SIZE = int(os.getenv("ANSWER_CACHE_SIZE", "500"))
CACHE_SECONDS = 6 * 3600

log = logging.getLogger("uvicorn.error")
recent = defaultdict(deque)
answers = OrderedDict()


def cache_key(body):
    return " ".join(body.question.lower().split()), body.as_of or date.today()


def cached(body):
    hit = answers.get(cache_key(body))
    if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
        answers.move_to_end(cache_key(body))
        return hit[1]
    return None


def remember(body, result):
    """Keep answers that cited the law; a repeated question is then answered without any model call."""
    if result.get("citations"):
        answers[cache_key(body)] = (time.monotonic(), result)
        while len(answers) > CACHE_SIZE:
            answers.popitem(last=False)


@asynccontextmanager
async def lifespan(app):
    for name in ("GOOGLE_API_KEY", "DATABASE_URL"):
        if not os.getenv(name):
            log.warning("%s is not set in .env; questions will fail until it is.", name)
    yield
    if not store.pool.closed:
        store.pool.close()


app = FastAPI(title="TaxChronos", version="1.0.0", lifespan=lifespan)

origins = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "").split(",") if o.strip()]
if origins:
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["GET", "POST"], allow_headers=["Content-Type"])


class Question(BaseModel):
    question: str = Field(min_length=2, max_length=1000)
    as_of: date | None = None

    @field_validator("question")
    @classmethod
    def not_blank(cls, value):
        value = value.strip()
        if len(value) < 2:
            raise ValueError("question is empty")
        return value

    @field_validator("as_of")
    @classmethod
    def in_range(cls, value):
        if value and not EARLIEST <= value <= date.today():
            raise ValueError(f"as_of must be between {EARLIEST} and today")
        return value


def throttle(ip):
    now = time.monotonic()
    for key in [k for k, hits in recent.items() if not hits or now - hits[-1] > 60]:
        del recent[key]
    hits = recent[ip]
    while hits and now - hits[0] > 60:
        hits.popleft()
    if len(hits) >= REQUESTS_PER_MINUTE:
        raise HTTPException(429, "Too many questions, try again in a minute.")
    hits.append(now)


def client_ip(request):
    # On Vercel every request arrives from its proxy, so the rate limit needs the visitor's address from
    # this header. Vercel sets it itself; anywhere else a visitor could fake it, so it is ignored.
    if os.getenv("VERCEL"):
        forwarded = request.headers.get("x-vercel-forwarded-for", "").split(",")[0].strip()
        if forwarded:
            return forwarded
    return request.client.host if request.client else "unknown"


def event(name, data):
    return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(UI)


app.mount("/static", StaticFiles(directory=UI.parent), name="static")


# HEAD as well as GET: UptimeRobot's free plan only sends HEAD, and a GET-only route answers it with 405.
@app.api_route("/health", methods=["GET", "HEAD"])
def health():
    return {"ok": True}  # liveness only: Render restarts on failure, so a slow database must not fail it


@app.api_route("/health/db", methods=["GET", "HEAD"])
def health_db():
    try:
        store.ping()
    except Exception:
        log.exception("health check failed")
        return JSONResponse({"ok": False, "database": "unreachable"}, status_code=503)
    return {"ok": True, "database": "ok"}


@app.get("/sources")
def sources():
    """Documents in the index, with how many chunks are current and how many are historical."""
    try:
        rows = store.sources()
    except Exception:
        log.exception("listing sources failed")
        raise HTTPException(503, "The index is unavailable right now.")
    return [
        {**row, "superseded": row["chunks"] - row["current"], "effective_from": str(row["effective_from"])}
        for row in rows
    ]


@app.post("/ask")
def ask(body: Question, request: Request):
    """Answer in one JSON response, for scripts and clients that do not read Server-Sent Events."""
    if hit := cached(body):
        return hit
    throttle(client_ip(request))
    try:
        state = graph.invoke({"question": body.question, "as_of": body.as_of})
    except Exception as error:
        log.exception("answering failed")
        raise HTTPException(502, llm.user_message(error))
    result = {**state["response"], "query": state.get("query")}
    remember(body, result)
    return result


@app.post("/chat")
def chat(body: Question, request: Request):
    """Stream each graph step as an SSE `step` event, the answer text as `token` events while it is
    written, then the final answer with citations as `answer` (or `error`)."""
    hit = cached(body)
    if not hit:
        throttle(client_ip(request))

    def stream():
        if hit:
            yield event("step", {"node": "cache", "query": hit.get("query")})
            yield event("answer", hit)
            return
        query, start, timings = None, time.monotonic(), []
        mark = start
        try:
            for mode, chunk in graph.stream({"question": body.question, "as_of": body.as_of}, stream_mode=["updates", "custom"]):
                if mode == "custom":
                    yield event("token", {"text": chunk["token"]})
                    continue
                for node, state in chunk.items():
                    now = time.monotonic()
                    timings.append(f"{node} {now - mark:.1f}s")
                    mark = now
                    query = (state or {}).get("query") or query
                    yield event("step", {"node": node, "query": (state or {}).get("query")})
                    if state and "response" in state:
                        remember(body, {**state["response"], "query": query})
                        yield event("answer", state["response"])
            log.info("answered in %.1fs: %s", time.monotonic() - start, ", ".join(timings))
        except Exception as error:
            log.exception("answering failed")
            yield event("error", {"message": llm.user_message(error)})

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
