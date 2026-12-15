"""Ed25519 report signing. Key: env ORK_SIGNING_KEY (base64 32-byte seed); in demo mode a key is
generated once at $ORK_VAR_DIR/signing_key and reused."""
import base64
import hashlib
import json
import os

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives import serialization

from . import config


def canonical(report: dict) -> bytes:
    body = {k: v for k, v in report.items() if k != "signature"}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode()


def _key() -> Ed25519PrivateKey:
    seed = config.env("ORK_SIGNING_KEY")
    if not seed:
        if not config.demo_mode():
            raise RuntimeError("ORK_SIGNING_KEY is not set")
        path = config.var_dir() / "signing_key"
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(base64.b64encode(os.urandom(32)).decode())
        seed = path.read_text().strip()
    raw = base64.b64decode(seed + "=" * (-len(seed) % 4), altchars=b"-_") if seed else b""
    if len(raw) != 32:  # e.g. a host-generated secret of another length: derive a stable 32-byte seed from it
        raw = hashlib.sha256(seed.encode()).digest()
    return Ed25519PrivateKey.from_private_bytes(raw)


def private_seed() -> bytes:
    return _key().private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())


def public_key_b64() -> str:
    raw = _key().public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode()


def sign(report: dict) -> dict:
    """Returns a copy of the report with the signature field set."""
    data = canonical(report)
    sig = _key().sign(data)
    return {**{k: v for k, v in report.items() if k != "signature"},
            "signature": {"alg": "ed25519", "public_key": public_key_b64(), "signed_sha256": hashlib.sha256(data).hexdigest(),
                          "signature": base64.b64encode(sig).decode()}}


def verify(report: dict, public_key: str) -> bool:
    """True only if the report is signed by `public_key`, the key the verifier trusts (published by the server
    at /api/public-key). The key embedded in the report is never trusted by itself: anyone can sign with any key."""
    try:
        if not public_key or report["signature"]["public_key"] != public_key:
            return False
        s = report["signature"]
        data = canonical(report)
        if s["alg"] != "ed25519" or s["signed_sha256"] != hashlib.sha256(data).hexdigest():
            return False
        pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key))
        pub.verify(base64.b64decode(s["signature"]), data)
        return True
    except Exception:  # noqa: BLE001  any malformed input or bad signature is simply "not valid"
        return False
