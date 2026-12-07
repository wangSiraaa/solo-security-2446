from __future__ import annotations

import hmac
import secrets
from pathlib import Path
from typing import Any

from .util import canonical_json, read_json, write_json_atomic


class TrustStore:
    """Local HMAC trust anchor for the catalog simulation.

    Like ``proofdesk.trust.LocalTrust`` this stands in for a real PKI: the
    state directory is the trusted local machine and HMAC signatures make
    tampering visible.  A terminal receives the service/acceptance signers'
    secrets as an out-of-band *anchor set* (``trust-anchors.json``); it never
    needs the service's private signing state beyond those anchors.
    """

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self._keys: dict[str, str] = read_json(self.path, default={}) or {}
        if not self._keys:
            write_json_atomic(self.path, self._keys)
        try:
            self.path.chmod(0o600)
        except OSError:
            pass

    def secret_for(self, key_id: str) -> bytes:
        if key_id not in self._keys:
            self._keys[key_id] = secrets.token_hex(32)
            write_json_atomic(self.path, self._keys)
            try:
                self.path.chmod(0o600)
            except OSError:
                pass
        return self._keys[key_id].encode("ascii")

    @staticmethod
    def signing_body(doc: dict[str, Any]) -> dict[str, Any]:
        # ``signature`` and underscore-prefixed local transport metadata are
        # never covered by a signature.
        return {
            k: v
            for k, v in doc.items()
            if k != "signature" and not k.startswith("_")
        }

    def sign(self, key_id: str, doc: dict[str, Any]) -> dict[str, Any]:
        out = dict(doc)
        out.pop("signature", None)
        out["signature_key"] = key_id
        out["signature"] = hmac.new(
            self.secret_for(key_id),
            canonical_json(self.signing_body(out)),
            "sha256",
        ).hexdigest()
        return out

    @staticmethod
    def verify_with(doc: dict[str, Any], secrets: dict[str, str]) -> bool:
        if not isinstance(doc, dict) or "signature" not in doc:
            return False
        key_id = doc.get("signature_key")
        if not key_id or key_id not in secrets:
            return False
        expected = hmac.new(
            secrets[key_id].encode("ascii"),
            canonical_json(TrustStore.signing_body(doc)),
            "sha256",
        ).hexdigest()
        return hmac.compare_digest(str(doc.get("signature", "")), expected)

    def verify(self, doc: dict[str, Any]) -> bool:
        return self.verify_with(doc, self._keys)

    def anchor_set(self, key_ids: list[str]) -> dict[str, str]:
        """Return the verification secrets for the given signer ids."""
        return {kid: self.secret_for(kid).decode("ascii") for kid in key_ids}
