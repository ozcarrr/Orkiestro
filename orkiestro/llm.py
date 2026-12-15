"""LLM wrapper over OpenRouter: timeout, bounded retry with backoff, Pydantic validation with one repair call,
cost accounting (billed cost reported by OpenRouter, price table as fallback), and the per-run budget."""
import json
import math
import random
import threading
import time

import httpx
from pydantic import BaseModel, ValidationError

from . import config, openrouter, trace

MAX_RETRIES = 4
_sleep = time.sleep  # patched in tests


class BudgetExceeded(Exception):
    pass


class StepError(Exception):
    pass


def cost_of(tokens_in: int, tokens_out: int, model: str | None = None) -> float:
    pr = config.prices(model or config.model())
    return (tokens_in * pr["input"] + tokens_out * pr["output"]) / 1e6


def _retryable(e: Exception) -> bool:
    if isinstance(e, openrouter.APIError):
        return e.status in (408, 429) or e.status >= 500
    return isinstance(e, (TimeoutError, httpx.TimeoutException, httpx.TransportError))


def _with_timeout(fn, seconds: float, on_late=None):
    """Run fn in a daemon thread and give up after `seconds` (a hung call cannot block the run).
    A reply that arrives after we gave up is still billed by the provider: on_late(result) records it."""
    box: dict = {}
    lock = threading.Lock()

    def target():
        try:
            r = fn()
            with lock:
                box["r"] = r
                late = box.get("abandoned")
            if late and on_late:
                on_late(r)
        except BaseException as e:  # noqa: BLE001
            box["e"] = e
    t = threading.Thread(target=target, daemon=True)
    t.start()
    t.join(seconds)
    with lock:
        if "r" not in box and "e" not in box:
            box["abandoned"] = True
            raise TimeoutError(f"LLM call exceeded {seconds:g}s")
    if "e" in box:
        raise box["e"]
    return box["r"]


def _lower_types(schema):
    """Tool declarations are written with Gemini-style upper-case types; JSON Schema wants lower case."""
    if isinstance(schema, dict):
        return {k: (v.lower() if k == "type" and isinstance(v, str) else _lower_types(v)) for k, v in schema.items()}
    if isinstance(schema, list):
        return [_lower_types(x) for x in schema]
    return schema


def to_tools(decls: list[dict]) -> list[dict]:
    return [{"type": "function", "function": {"name": d["name"], "description": d["description"],
                                              "parameters": _lower_types(d["parameters"])}} for d in decls]


def normalize(v: list[float], dim: int) -> list[float]:
    """Truncate to `dim` and L2-normalize. gemini-embedding-001 is Matryoshka-trained, so a prefix is a valid
    lower-dimensional embedding once renormalized (used if the provider ignores the dimensions parameter)."""
    v = v[:dim]
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _usage_cost(r: dict) -> tuple[tuple[int, int], float]:
    """((tokens_in, tokens_out), cost): the billed cost OpenRouter reports, else the price table."""
    u = r.get("usage") or {}
    t_in, t_out = int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)
    return (t_in, t_out), (float(u["cost"]) if u.get("cost") is not None else cost_of(t_in, t_out))


def message_of(r: dict) -> dict:
    return ((r.get("choices") or [{}])[0].get("message")) or {}


class LLM:
    def __init__(self, run_id):
        self.run_id = run_id

    def _check_budget(self):
        if trace.run_cost(self.run_id) >= config.run_budget():
            raise BudgetExceeded(f"run budget ${config.run_budget():.2f} exceeded")
        if config.daily_budget_enforced() and trace.cost_today() >= config.daily_budget():
            raise BudgetExceeded(f"daily budget ${config.daily_budget():.2f} for all runs reached")

    def _late(self, label):
        def record(r):
            u, cost = _usage_cost(r)
            trace.step(self.run_id, "system", "llm", f"{label}: late reply after timeout, billed",
                       {"label": label}, {}, u[0], u[1], cost, 0)
        return record

    def _call(self, req: dict) -> dict:
        return openrouter.chat(req["messages"], config.llm_timeout() + 3, tools=req.get("tools"),
                               json_schema=req.get("json_schema"))

    def _raw(self, req: dict) -> dict:
        return _with_timeout(lambda: self._call(req), config.llm_timeout(), self._late(getattr(self, "_label", "call")))

    def generate(self, agent, label, req: dict) -> dict:
        """One logged LLM call with retries. Returns the raw OpenRouter response."""
        self._check_budget()
        for attempt in range(MAX_RETRIES + 1):
            t0 = time.time()
            try:
                self._label = label
                r = self._raw(req)
                break
            except Exception as e:  # noqa: BLE001
                if not _retryable(e) or attempt == MAX_RETRIES:
                    trace.step(self.run_id, agent, "error", f"{label}: {type(e).__name__}: {e}"[:160])
                    raise
                delay = min(2 ** attempt, 16) * (0.5 + random.random())
                trace.step(self.run_id, agent, "retry",
                           f"{label}: {type(e).__name__} (attempt {attempt + 1}/{MAX_RETRIES}), retry in {delay:.1f}s")
                _sleep(delay)
        u = r.get("usage") or {}
        (t_in, t_out), cost = _usage_cost(r)
        msg = message_of(r)
        calls = [c["function"]["name"] for c in (msg.get("tool_calls") or [])]
        trace.step(self.run_id, agent, "llm", f"{label}: {t_in} in / {t_out} out" + (f", calls {calls}" if calls else ""),
                   {"label": label, "model": r.get("model")},
                   {"text": (msg.get("content") or "")[:1500] if not calls else "", "calls": calls,
                    "cost_source": "openrouter" if u.get("cost") is not None else "price_table"},
                   t_in, t_out, cost, int((time.time() - t0) * 1000))
        self._check_budget()
        return r

    def structured(self, agent, label, prompt, model: type[BaseModel], system=None):
        def req(user):
            msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": user}]
            return {"messages": msgs, "json_schema": (model.__name__, model.model_json_schema())}
        r = self.generate(agent, label, req(prompt))
        text = message_of(r).get("content") or ""
        try:
            return model.model_validate_json(text)
        except ValidationError as e:
            trace.step(self.run_id, agent, "retry", f"{label}: invalid output, repair call: {str(e)[:100]}")
            repair = (f"{prompt}\n\nYour previous answer was:\n{text[:3000]}\n\n"
                      f"It failed validation:\n{str(e)[:1500]}\nReturn corrected JSON only.")
            r = self.generate(agent, label + " (repair)", req(repair))
            try:
                return model.model_validate_json(message_of(r).get("content") or "")
            except ValidationError as e2:
                trace.step(self.run_id, agent, "error", f"{label}: output still invalid after repair")
                raise StepError(f"{label}: invalid structured output: {e2}") from e2

    def tool_loop(self, agent, system, goal, decls, execute, max_calls=25, should_stop=None):
        """Function-calling loop. execute(name, args) -> dict. Stops at max_calls tool calls,
        when the model stops calling tools, or when should_stop() returns a reason string."""
        tools = to_tools(decls)
        messages = [{"role": "system", "content": system}, {"role": "user", "content": goal}]
        used = 0
        while used < max_calls:
            r = self.generate(agent, f"{agent} step {used}", {"messages": messages, "tools": tools})
            msg = message_of(r)
            calls = msg.get("tool_calls") or []
            if not calls:
                return used
            messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
            for c in calls:
                if used >= max_calls:
                    out = {"error": "tool call limit reached"}
                else:
                    used += 1
                    try:
                        args = json.loads(c["function"].get("arguments") or "{}")
                        out = execute(c["function"]["name"], args if isinstance(args, dict) else {})
                    except json.JSONDecodeError as e:
                        out = {"error": f"arguments are not valid JSON: {e}"}
                messages.append({"role": "tool", "tool_call_id": c.get("id", ""), "content": json.dumps(out, default=str)})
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
                r = _with_timeout(lambda: openrouter.embed(texts, config.llm_timeout() + 3, dimensions=config.EMBED_DIM),
                                  config.llm_timeout())
                break
            except Exception as e:  # noqa: BLE001
                if not _retryable(e) or attempt == MAX_RETRIES:
                    raise
                trace.step(self.run_id, "system", "retry", f"embed: {type(e).__name__} (attempt {attempt + 1})")
                _sleep(min(2 ** attempt, 16) * (0.5 + random.random()))
        u = r.get("usage") or {}
        tokens = int(u.get("prompt_tokens") or u.get("total_tokens") or 0)
        cost = float(u["cost"]) if u.get("cost") is not None else tokens * config.EMBED_PRICE / 1e6
        trace.step(self.run_id, "system", "llm", f"embed {len(texts)} text(s), {tokens} tokens",
                   {}, {}, tokens, 0, cost, int((time.time() - t0) * 1000))
        rows = sorted(r["data"], key=lambda d: d.get("index", 0))
        return [normalize(d["embedding"], config.EMBED_DIM) for d in rows]
