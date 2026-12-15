"""Minimal OpenRouter client (OpenAI-compatible HTTP API) over httpx. No retries here: callers own retry policy."""
import httpx

from . import config

BASE_URL = "https://openrouter.ai/api/v1"


class APIError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"{status}: {message}")
        self.status = status


def _post(path: str, body: dict, timeout: float) -> dict:
    key = config.env("OPENROUTER_API_KEY")
    if not key:
        raise APIError(401, "OPENROUTER_API_KEY is not set")
    r = httpx.post(BASE_URL + path, json=body, timeout=timeout,
                   headers={"Authorization": f"Bearer {key}", "X-Title": "Orkiestro"})
    if r.status_code >= 400:
        try:
            msg = r.json().get("error", {}).get("message") or r.text[:300]
        except ValueError:
            msg = r.text[:300]
        raise APIError(r.status_code, str(msg)[:300])
    data = r.json()
    if isinstance(data, dict) and data.get("error"):  # OpenRouter can answer 200 with an error body
        e = data["error"]
        raise APIError(int(e.get("code") or 502), str(e.get("message"))[:300])
    return data


def chat(messages: list[dict], timeout: float, tools: list[dict] | None = None,
         json_schema: tuple[str, dict] | None = None, model: str | None = None) -> dict:
    body = {"model": model or config.model(), "messages": messages, "temperature": 0,
            "usage": {"include": True}}  # ask OpenRouter to report the billed cost
    if tools:
        body["tools"] = tools
    if json_schema:
        body["response_format"] = {"type": "json_schema",
                                   "json_schema": {"name": json_schema[0], "schema": json_schema[1]}}
    return _post("/chat/completions", body, timeout)


def embed(texts: list[str], timeout: float, model: str | None = None, dimensions: int | None = None) -> dict:
    body = {"model": model or config.embed_model(), "input": texts}
    if dimensions:
        body["dimensions"] = dimensions
    return _post("/embeddings", body, timeout)
