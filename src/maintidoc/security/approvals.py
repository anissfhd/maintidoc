"""Preuve cryptographique de validation humaine.

Le serveur MCP refuse de créer un ticket sans un jeton signé, lié au contenu exact du
brouillon. L'agent ne possède pas le secret : même manipulé par une injection de prompt, il
ne peut ni fabriquer une validation ni modifier un brouillon après sa validation.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

VALIDITY_SECONDS = 600
DRAFT_FIELDS = ("equipment_id", "title", "description", "priority", "idempotency_key")


class ApprovalError(ValueError):
    pass


def draft_digest(draft: dict[str, Any]) -> str:
    canonical = json.dumps(
        {k: str(draft.get(k, "")) for k in DRAFT_FIELDS}, sort_keys=True, ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def sign_approval(draft: dict[str, Any], approver: str, role: str, secret: str) -> str:
    payload = {
        "draft": draft_digest(draft),
        "approver": approver,
        "role": role,
        "exp": int(time.time()) + VALIDITY_SECONDS,
    }
    body = base64.urlsafe_b64encode(json.dumps(payload, sort_keys=True).encode()).decode()
    signature = hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{signature}"


def verify_approval(token: str, draft: dict[str, Any], secret: str) -> dict[str, Any]:
    try:
        body, signature = token.split(".", 1)
    except ValueError as exc:
        raise ApprovalError("jeton de validation illisible") from exc
    expected = hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected.encode(), signature.encode()):
        raise ApprovalError("signature de validation incorrecte")
    payload = json.loads(base64.urlsafe_b64decode(body))
    if payload["exp"] < time.time():
        raise ApprovalError("validation expirée")
    if payload["draft"] != draft_digest(draft):
        raise ApprovalError("le ticket diffère du brouillon validé")
    return payload
