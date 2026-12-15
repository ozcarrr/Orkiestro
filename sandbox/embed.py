"""Embeddings: google/gemini-embedding-001 via OpenRouter (disk-cached by sha256 of text) or deterministic fake vectors."""
import hashlib
import json
import math
import os
import random
import sys
import time
from pathlib import Path

DIM = 768
MODEL = "google/gemini-embedding-001"
# Cache namespaced by provider, model and dimension so vectors from different sources never mix.
CACHE_DIR = Path(__file__).resolve().parent.parent / "var" / "embed_cache" / "openrouter-gemini-embedding-001-768"


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _normalize(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def fake_vector(text):
    rng = random.Random(int(_sha(text), 16))
    return _normalize([rng.gauss(0, 1) for _ in range(DIM)])


def _api_batch(batch, max_tries=6):
    import httpx

    from orkiestro import llm, openrouter
    delay = 2.0
    for attempt in range(max_tries):
        try:
            res = openrouter.embed(batch, 60, model=MODEL, dimensions=DIM)
            rows = sorted(res["data"], key=lambda d: d.get("index", 0))
            return [llm.normalize(d["embedding"], DIM) for d in rows]
        except (openrouter.APIError, httpx.HTTPError, OSError) as e:
            status = getattr(e, "status", 0)
            if status == 402:
                raise RuntimeError("OpenRouter key has no credit left or hit its usage limit") from e
            if (status in (0, 408, 429) or status >= 500) and attempt < max_tries - 1:
                time.sleep(delay)
                delay = min(delay * 2, 30)
                continue
            raise


def embed_texts(texts, mode):
    """Return a list of 768-dim unit vectors, one per text."""
    if mode == "fake":
        return [fake_vector(t) for t in texts]
    if mode not in ("gemini", "api"):  # "gemini" kept as an alias: the model is still Gemini, served via OpenRouter
        raise ValueError(f"unknown embed mode {mode!r}")
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    out = {}
    missing = []
    for t in dict.fromkeys(texts):
        p = CACHE_DIR / (_sha(t) + ".json")
        if p.exists():
            out[t] = json.loads(p.read_text())
        else:
            missing.append(t)
    if missing:
        for i in range(0, len(missing), 50):
            batch = missing[i:i + 50]
            print(f"embedding {i + len(batch)}/{len(missing)} new texts", file=sys.stderr, flush=True)
            vecs = _api_batch(batch)
            for t, v in zip(batch, vecs):
                v = _normalize(v)
                out[t] = v
                tmp = CACHE_DIR / (_sha(t) + ".tmp")
                tmp.write_text(json.dumps(v))
                os.replace(tmp, CACHE_DIR / (_sha(t) + ".json"))
    return [out[t] for t in texts]
