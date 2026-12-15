"""Gemini wrapper: timeout, bounded retry with backoff, Pydantic validation with one repair call,
cost accounting, and the per-run budget."""
import random
import time

from google import genai
from google.genai import errors, types
from pydantic import BaseModel, ValidationError

from . import config, trace

TIMEOUT_S = 30
MAX_RETRIES = 4
_sleep = time.sleep  # patched in tests


class BudgetExceeded(Exception):
    pass


class StepError(Exception):
    pass


def cost_of(tokens_in: int, tokens_out: int) -> float:
    return (tokens_in * config.PRICES["input"] + tokens_out * config.PRICES["output"]) / 1e6


def _retryable(e: Exception) -> bool:
    if isinstance(e, errors.APIError):
        return e.code == 429 or (e.code or 0) >= 500
    name = type(e).__name__
    return isinstance(e, TimeoutError) or "Timeout" in name or "ConnectError" in name or "ReadError" in name


class LLM:
    def __init__(self, run_id):
        self.run_id = run_id
        self._client = None

    @property
    def client(self):
        if self._client is None:
            self._client = genai.Client(http_options=types.HttpOptions(timeout=TIMEOUT_S * 1000))
        return self._client

    def _check_budget(self):
        if trace.run_cost(self.run_id) >= config.run_budget():
            raise BudgetExceeded(f"run budget ${config.run_budget():.2f} exceeded")

    def _raw(self, contents, cfg):
        return self.client.models.generate_content(model=config.model(), contents=contents, config=cfg)

    def generate(self, agent, label, contents, cfg):
        """One logged Gemini call with retries. Returns the raw response."""
        self._check_budget()
        for attempt in range(MAX_RETRIES + 1):
            t0 = time.time()
            try:
                r = self._raw(contents, cfg)
                break
            except Exception as e:  # noqa: BLE001
                if not _retryable(e) or attempt == MAX_RETRIES:
                    trace.step(self.run_id, agent, "error", f"{label}: {type(e).__name__}: {e}"[:160])
                    raise
                delay = min(2 ** attempt, 16) * (0.5 + random.random())
                trace.step(self.run_id, agent, "retry",
                           f"{label}: {type(e).__name__} (attempt {attempt + 1}/{MAX_RETRIES}), retry in {delay:.1f}s")
                _sleep(delay)
        u = r.usage_metadata
        t_in = (u.prompt_token_count or 0) if u else 0
        t_out = ((u.candidates_token_count or 0) + (getattr(u, "thoughts_token_count", 0) or 0)) if u else 0
        calls = [c.name for c in (r.function_calls or [])]
        trace.step(self.run_id, agent, "llm", f"{label}: {t_in} in / {t_out} out" + (f", calls {calls}" if calls else ""),
                   {"label": label}, {"text": (r.text or "")[:1500] if not calls else "", "calls": calls},
                   t_in, t_out, cost_of(t_in, t_out), int((time.time() - t0) * 1000))
        self._check_budget()
        return r

    def structured(self, agent, label, prompt, model: type[BaseModel], system=None):
        cfg = types.GenerateContentConfig(system_instruction=system, response_mime_type="application/json",
                                          response_schema=model, temperature=0)
        r = self.generate(agent, label, prompt, cfg)
        try:
            return model.model_validate_json(r.text or "")
        except ValidationError as e:
            trace.step(self.run_id, agent, "retry", f"{label}: invalid output, repair call: {str(e)[:100]}")
            repair = (f"{prompt}\n\nYour previous answer was:\n{(r.text or '')[:3000]}\n\n"
                      f"It failed validation:\n{str(e)[:1500]}\nReturn corrected JSON only.")
            r = self.generate(agent, label + " (repair)", repair, cfg)
            try:
                return model.model_validate_json(r.text or "")
            except ValidationError as e2:
                trace.step(self.run_id, agent, "error", f"{label}: output still invalid after repair")
                raise StepError(f"{label}: invalid structured output: {e2}") from e2

    def tool_loop(self, agent, system, goal, decls, execute, max_calls=25, should_stop=None):
        """Function-calling loop. execute(name, args) -> dict. Stops at max_calls tool calls,
        when the model stops calling tools, or when should_stop() returns a reason string."""
        cfg = types.GenerateContentConfig(
            system_instruction=system, temperature=0,
            tools=[types.Tool(function_declarations=decls)],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))
        contents = [types.Content(role="user", parts=[types.Part.from_text(text=goal)])]
        used = 0
        while used < max_calls:
            r = self.generate(agent, f"{agent} step {used}", contents, cfg)
            calls = r.function_calls or []
            if not calls:
                return used
            contents.append(r.candidates[0].content)
            parts = []
            for fc in calls:
                if used >= max_calls:
                    out = {"error": "tool call limit reached"}
                else:
                    used += 1
                    out = execute(fc.name, dict(fc.args or {}))
                parts.append(types.Part.from_function_response(name=fc.name, response={"result": out}))
            contents.append(types.Content(role="user", parts=parts))
            reason = should_stop() if should_stop else None
            if reason:
                trace.step(self.run_id, agent, "decision", f"{agent} stopped: {reason}")
                return used
        return used

    def embed(self, texts: list[str]) -> list[list[float]]:
        self._check_budget()
        for attempt in range(MAX_RETRIES + 1):
            t0 = time.time()
            try:
                r = self.client.models.embed_content(
                    model=config.embed_model(), contents=texts,
                    config=types.EmbedContentConfig(output_dimensionality=768))
                break
            except Exception as e:  # noqa: BLE001
                if not _retryable(e) or attempt == MAX_RETRIES:
                    raise
                trace.step(self.run_id, "system", "retry", f"embed: {type(e).__name__} (attempt {attempt + 1})")
                _sleep(min(2 ** attempt, 16) * (0.5 + random.random()))
        tokens = sum(len(t) for t in texts) // 4 + 1
        trace.step(self.run_id, "system", "llm", f"embed {len(texts)} text(s), ~{tokens} tokens",
                   {}, {}, tokens, 0, tokens * config.PRICES["embed"] / 1e6, int((time.time() - t0) * 1000))
        return [e.values for e in r.embeddings]
