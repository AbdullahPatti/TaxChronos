import os

import httpx
from dotenv import load_dotenv
from google import genai
from google.genai import errors, types

load_dotenv()

FAST = os.getenv("FAST_MODEL", "gemini-3.5-flash-lite")
# flash-lite answers too: on the free tier it is the model that keeps answering while the larger ones are
# out of quota (429) or overloaded (503). They stay in the chain, tried when flash-lite fails.
SMART = os.getenv("SMART_MODEL", "gemini-3.5-flash-lite")
FALLBACKS = os.getenv("FALLBACK_MODEL", "gemini-3.5-flash,gemini-3.8-flash,gemini-3.1-flash-lite").split(",")
# Gemini 3 models think before answering by default, which adds seconds to every call.
# Routing and grading need almost none; the answer needs a little. Set to "" to use the model default.
THINKING = {"fast": os.getenv("FAST_THINKING", "minimal"), "smart": os.getenv("SMART_THINKING", "low")}
EMBEDDER = "gemini-embedding-001"
DIMENSIONS = 768

QUOTA = "The AI service has hit its daily limit. Please try again later."
BUSY = "The AI service is busy right now. Please try again in a minute."
FAILED = "Something went wrong while answering. Please try again."

# Quota errors (429) are not retried on the same model: generate() moves straight to the next model,
# which answers in seconds instead of waiting out the free-tier limit. A model that hangs is given up on after
# 20 s (and one retry) and the next one is asked, instead of leaving the user waiting with no end.
QUICK = types.HttpOptions(
    timeout=20_000,
    retry_options=types.HttpRetryOptions(attempts=2, initial_delay=1, max_delay=4, http_status_codes=[500, 502, 503, 504])
)
PATIENT = types.HttpOptions(timeout=120_000, retry_options=types.HttpRetryOptions(attempts=8, initial_delay=5, max_delay=90))

client = None


def get_client():
    """Create the Gemini client on first use, so the server starts even before a key is configured."""
    global client
    if client is None:
        if not (os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")):
            raise RuntimeError("GOOGLE_API_KEY is not set. Add it to .env (see .env.example).")
        client = genai.Client(http_options=QUICK)
    return client


def embed(texts, task="RETRIEVAL_QUERY"):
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
    return isinstance(error, (errors.ServerError, httpx.TransportError)) or error.code in (404, 429)


def user_message(error):
    """What to tell the user when no Gemini model could answer."""
    code = getattr(error, "code", None)
    if code == 429:
        return QUOTA
    if code in (500, 502, 503, 504) or isinstance(error, httpx.TransportError):
        return BUSY
    return FAILED


def rejects_thinking(error, config):
    return getattr(error, "code", None) == 400 and config is not None and config.thinking_config is not None and "think" in str(error).lower()


def generate(model, prompt, config):
    chain = [model] + [m for m in FALLBACKS if m != model]
    for candidate in chain:
        try:
            return get_client().models.generate_content(model=candidate, contents=prompt, config=config)
        except (errors.APIError, httpx.TransportError) as error:
            if rejects_thinking(error, config):
                # This model does not accept the thinking level: ask it again with its default.
                return generate(candidate, prompt, config.model_copy(update={"thinking_config": None}))
            if candidate == chain[-1] or not can_fall_back(error):
                raise


def stream(prompt, model=SMART, think=True):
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
            return
        except (errors.APIError, httpx.TransportError) as error:
            if rejects_thinking(error, config) and not sent:
                yield from stream(prompt, candidate, think=False)
                return
            if sent or candidate == chain[-1] or not can_fall_back(error):
                raise


def thinking(level):
    return types.ThinkingConfig(thinking_level=level) if level else None


def ask(prompt, schema=None, model=FAST):
    config = types.GenerateContentConfig(
        temperature=0,
        response_mime_type="application/json" if schema else None,
        response_schema=schema,
        thinking_config=thinking(THINKING["fast" if model == FAST else "smart"]),
    )
    response = generate(model, prompt, config)
    return response.parsed if schema else response.text.strip()
