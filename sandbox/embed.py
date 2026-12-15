"""Embeddings: Gemini (disk-cached by sha256 of text) or deterministic fake vectors."""
import hashlib
import json
import math
import os
import random
import time
from pathlib import Path

DIM = 768
CACHE_DIR = Path(__file__).resolve().parent.parent / "var" / "embed_cache"
MODEL = "gemini-embedding-001"


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _normalize(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def fake_vector(text):
    rng = random.Random(int(_sha(text), 16))
    return _normalize([rng.gauss(0, 1) for _ in range(DIM)])


def _gemini_batch(client, types, batch, max_tries=8):
    from google.genai import errors
    delay = 2.0
    for attempt in range(max_tries):
        try:
            res = client.models.embed_content(
                model=MODEL, contents=batch,
                config=types.EmbedContentConfig(output_dimensionality=DIM))
            return [list(e.values) for e in res.embeddings]
        except errors.APIError as e:
            code = getattr(e, "code", 0) or 0
            if (code == 429 or code >= 500) and attempt < max_tries - 1:
                time.sleep(delay)
                delay = min(delay * 2, 60)
                continue
            raise


def embed_texts(texts, mode):
    """Return a list of 768-dim unit vectors, one per text."""
    if mode == "fake":
        return [fake_vector(t) for t in texts]
    if mode != "gemini":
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
        from dotenv import load_dotenv
        from google import genai
        from google.genai import types
        load_dotenv(Path(__file__).resolve().parent.parent / ".env")
        client = genai.Client()
        for i in range(0, len(missing), 100):
            batch = missing[i:i + 100]
            vecs = _gemini_batch(client, types, batch)
            for t, v in zip(batch, vecs):
                v = _normalize(v)
                out[t] = v
                tmp = CACHE_DIR / (_sha(t) + ".tmp")
                tmp.write_text(json.dumps(v))
                os.replace(tmp, CACHE_DIR / (_sha(t) + ".json"))
    return [out[t] for t in texts]
