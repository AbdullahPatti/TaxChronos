import logging
import os

import groq
import httpx
from dotenv import load_dotenv
from google import genai
from google.genai import errors, types

load_dotenv()

FAST = os.getenv("FAST_MODEL", "gemini-3.5-flash-lite")
SMART = os.getenv("SMART_MODEL", "gemini-3.8-flash")
FALLBACKS = os.getenv("FALLBACK_MODEL", "gemini-3.5-flash,gemini-3.1-flash-lite").split(",")
# When every Gemini model is busy, out of quota or unreachable, Groq answers instead (only if GROQ_API_KEY is set).
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
TIMEOUT = 20  # seconds per call, on each provider, so nobody waits minutes for an answer
# Gemini 3 models think before answering by default, which adds seconds to every call.
# Routing and grading need almost none; the answer needs a little. Set to "" to use the model default.
THINKING = {"fast": os.getenv("FAST_THINKING", "minimal"), "smart": os.getenv("SMART_THINKING", "low")}
EMBEDDER = "gemini-embedding-001"
DIMENSIONS = 768

QUOTA = "The AI service has hit its daily limit. Please try again later."
BUSY = "The AI service is busy right now. Please try again in a minute."
FAILED = "Something went wrong while answering. Please try again."
BRACKETS = str.maketrans("【】", "[]")  # gpt-oss cites as 【1】; the app reads [1]

# One retry at most, and none when Groq is there to take over: a hung model would otherwise cost two full
# timeouts before the fallback starts. Quota errors (429) are not retried on the same model: generate() moves
# straight to the next model, which answers in seconds instead of waiting out the free-tier limit.
QUICK = types.HttpOptions(
    timeout=TIMEOUT * 1000,
    retry_options=types.HttpRetryOptions(
        attempts=1 if os.getenv("GROQ_API_KEY") else 2, initial_delay=1, max_delay=4, http_status_codes=[500, 502, 503, 504]
    ),
)
PATIENT = types.HttpOptions(timeout=120_000, retry_options=types.HttpRetryOptions(attempts=8, initial_delay=5, max_delay=90))

log = logging.getLogger("uvicorn.error")
client = None
backup = None


def get_client():
    """Create the Gemini client on first use, so the server starts even before a key is configured."""
    global client
    if client is None:
        if not (os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")):
            raise RuntimeError("GOOGLE_API_KEY is not set. Add it to .env (see .env.example).")
        client = genai.Client(http_options=QUICK)
    return client


def get_backup():
    """The Groq client, or None when GROQ_API_KEY is not set: then the app runs on Gemini alone."""
    global backup
    if backup is None and os.getenv("GROQ_API_KEY"):
        backup = groq.Groq(timeout=TIMEOUT, max_retries=1)
    return backup


def embed(texts, task="RETRIEVAL_QUERY"):
    # Groq has no embedding model, so retrieval always needs Gemini.
    response = get_client().models.embed_content(
        model=EMBEDDER,
        contents=texts,
        config=types.EmbedContentConfig(
            task_type=task,
            output_dimensionality=DIMENSIONS,
            http_options=PATIENT if task == "RETRIEVAL_DOCUMENT" else None,
        ),
    )
    return [e.values for e in response.embeddings]


def can_fall_back(error):
    return isinstance(error, errors.ServerError) or error.code in (404, 429)


def worth_backup(error):
    """Overloaded, out of quota, retired model, timed out or unreachable: another provider may still answer."""
    return isinstance(error, httpx.TransportError) or (isinstance(error, errors.APIError) and can_fall_back(error))


def describe(error):
    code = getattr(error, "code", None) or getattr(error, "status_code", None)
    return f"{type(error).__name__}{f' {code}' if code else ''}: {str(error)[:200]}"


def user_message(error):
    """What to tell the user when no provider could answer."""
    code = getattr(error, "code", None) or getattr(error, "status_code", None)
    if code == 429:
        return QUOTA
    if code in (500, 502, 503, 504) or isinstance(error, (httpx.TransportError, groq.APIConnectionError)):
        return BUSY
    return FAILED


def rejects_thinking(error, config):
    return error.code == 400 and config is not None and config.thinking_config is not None and "think" in str(error).lower()


def generate(model, prompt, config):
    chain = [model] + [m for m in FALLBACKS if m != model]
    for candidate in chain:
        try:
            response = get_client().models.generate_content(model=candidate, contents=prompt, config=config)
            log.info("gemini answered (%s)", candidate)
            return response
        except errors.APIError as error:
            if rejects_thinking(error, config):
                # This model does not accept the thinking level: ask it again with its default.
                return generate(candidate, prompt, config.model_copy(update={"thinking_config": None}))
            if candidate == chain[-1] or not can_fall_back(error):
                raise
            log.warning("gemini %s failed, trying the next model: %s", candidate, describe(error))


def gemini_stream(prompt, model=SMART, think=True):
    """Yield the answer text piece by piece, falling back to the next model only if nothing was sent yet."""
    config = types.GenerateContentConfig(temperature=0, thinking_config=thinking(THINKING["smart"]) if think else None)
    chain = [model] + [m for m in FALLBACKS if m != model]
    for candidate in chain:
        sent = False
        try:
            for chunk in get_client().models.generate_content_stream(model=candidate, contents=prompt, config=config):
                if chunk.text:
                    sent = True
                    yield chunk.text
            log.info("gemini answered (%s)", candidate)
            return
        except errors.APIError as error:
            if rejects_thinking(error, config) and not sent:
                yield from gemini_stream(prompt, candidate, think=False)
                return
            if sent or candidate == chain[-1] or not can_fall_back(error):
                raise
            log.warning("gemini %s failed, trying the next model: %s", candidate, describe(error))


def groq_chat(prompt, **options):
    try:
        return get_backup().chat.completions.create(
            model=GROQ_MODEL, messages=[{"role": "user", "content": prompt}], temperature=0, **options
        )
    except Exception as error:
        log.warning("groq %s failed: %s", GROQ_MODEL, describe(error))
        raise


def stream(prompt, model=SMART, think=True):
    """Stream from Gemini; if it fails before sending any text, stream from Groq instead."""
    sent = False
    try:
        for piece in gemini_stream(prompt, model, think):
            sent = True
            yield piece
    except Exception as error:
        if sent or not worth_backup(error) or get_backup() is None:
            raise
        log.warning("gemini failed, falling back to groq: %s", describe(error))
        for chunk in groq_chat(prompt, stream=True):
            if chunk.choices and chunk.choices[0].delta.content:
                yield chunk.choices[0].delta.content.translate(BRACKETS)
        log.info("groq answered (%s)", GROQ_MODEL)


def thinking(level):
    return types.ThinkingConfig(thinking_level=level) if level else None


def ask(prompt, schema=None, model=FAST):
    config = types.GenerateContentConfig(
        temperature=0,
        response_mime_type="application/json" if schema else None,
        response_schema=schema,
        thinking_config=thinking(THINKING["fast" if model == FAST else "smart"]),
    )
    try:
        response = generate(model, prompt, config)
        return response.parsed if schema else response.text.strip()
    except Exception as error:
        if not worth_backup(error) or get_backup() is None:
            raise
        log.warning("gemini failed, falling back to groq: %s", describe(error))
    if schema:
        shape = {"type": "json_schema", "json_schema": {"name": schema.__name__, "schema": schema.model_json_schema()}}
        text = groq_chat(prompt, response_format=shape).choices[0].message.content
        result = schema.model_validate_json(text)
    else:
        result = groq_chat(prompt).choices[0].message.content.strip()
    log.info("groq answered (%s)", GROQ_MODEL)
    return result
