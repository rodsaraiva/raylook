"""Auth multi-usuário do dashboard interno (admin / estoque / logística).

3 usuários fixos via env (`RAYLOOK_USER_<ROLE>_HASH` com bcrypt).
Não há registro nem auto-reset — senha trocada manualmente via .env + redeploy.

Cookie assinado via HMAC-SHA256 (stdlib) carrega role + timestamp.
"""
from __future__ import annotations

import base64
import hmac
import json
import os
import time
from hashlib import sha256
from typing import Optional, Tuple

import bcrypt


ROLES = ("admin", "estoque", "logistica", "bernardo", "brenda", "test")
SESSION_MAX_AGE = 8 * 60 * 60  # 8h

# bcrypt de "test" — placeholder de acesso ao role de homologação `test`.
# TODO: remover (ou mover pra RAYLOOK_USER_TEST_HASH) antes de um prod real.
_TEST_FALLBACK_HASH = "$2b$12$q7jpadeGluXbtxHzfysuHO7lfWut8TQtIah9JWX8R06v5sCd7GUnu"


def _hash_for(role: str) -> str:
    env = (os.getenv(f"RAYLOOK_USER_{role.upper()}_HASH") or "").strip()
    if env:
        return env
    if role == "test":
        return _TEST_FALLBACK_HASH
    return ""


def is_staging_user(role: str) -> bool:
    """True se o role enxerga features em homologação (hoje só `test`)."""
    return role == "test"


def _secret() -> bytes:
    return (os.getenv("SESSION_SECRET")
            or os.getenv("DASHBOARD_AUTH_PASS")
            or "dev-secret").encode("utf-8")


def verify_credentials(username: str, password: str) -> Optional[str]:
    """Retorna o role (== username válido) ou None."""
    username = (username or "").strip().lower()
    if username not in ROLES:
        return None
    pw_hash = _hash_for(username)
    if not pw_hash:
        return None
    try:
        if bcrypt.checkpw((password or "").encode("utf-8"), pw_hash.encode("utf-8")):
            return username
    except (ValueError, TypeError):
        return None
    return None


def _b64url_encode(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def _b64url_decode(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


def make_session_token(role: str) -> str:
    payload = json.dumps({"r": role, "t": int(time.time())}, separators=(",", ":")).encode()
    body = _b64url_encode(payload)
    sig = hmac.new(_secret(), body.encode(), sha256).digest()
    return f"{body}.{_b64url_encode(sig)}"


def read_session_token(token: str) -> Optional[str]:
    """Lê o cookie e devolve o role. None se expirado, inválido ou falsificado."""
    if not token or token.count(".") != 1:
        return None
    body, sig_b64 = token.split(".", 1)
    try:
        expected = hmac.new(_secret(), body.encode(), sha256).digest()
        provided = _b64url_decode(sig_b64)
    except (ValueError, TypeError):
        return None
    if not hmac.compare_digest(expected, provided):
        return None
    try:
        data = json.loads(_b64url_decode(body))
    except (ValueError, TypeError):
        return None
    issued = int(data.get("t") or 0)
    if issued <= 0 or time.time() - issued > SESSION_MAX_AGE:
        return None
    role = data.get("r")
    return role if role in ROLES else None


# RBAC ----------------------------------------------------------------------
# Estados sensíveis (regress/cancel/restore) são exclusivos do admin.
# Tabela única de transições por papel. `can_advance` valida contra ela no
# backend e `allowed_transitions` a expõe via /api/me para o front desenhar os
# botões — as duas leituras da MESMA fonte. Antes o front tinha uma cópia das
# regras e ficou defasada ao surgir um papel novo.
_ETAPAS_ESTOQUE = (("pago", "pendente"), ("pago", "separado"),
                   ("pendente", "separado"))
_ETAPAS_LOGISTICA = (("separado", "enviado"),)

_TRANSICOES: dict = {
    "estoque": _ETAPAS_ESTOQUE,
    "logistica": _ETAPAS_LOGISTICA,
    # brenda toca o pacote de ponta a ponta (estoque + fechamento da logística).
    "brenda": _ETAPAS_ESTOQUE + _ETAPAS_LOGISTICA,
}


def tem_acesso_total(role: str) -> bool:
    """Papéis que avançam qualquer transição, sem consultar a tabela."""
    return role in ("admin", "test")


def allowed_transitions(role: str) -> Tuple[Tuple[str, str], ...]:
    """Pares (de, para) que o papel pode avançar. Consumido pelo /api/me."""
    if tem_acesso_total(role):
        return _ETAPAS_ESTOQUE + _ETAPAS_LOGISTICA
    return _TRANSICOES.get(role, ())


def can_advance(role: str, from_state: str, to_state: Optional[str] = None) -> bool:
    if tem_acesso_total(role):
        return True
    permitidas = _TRANSICOES.get(role, ())
    target = (to_state or "").strip() or None
    if target is None:
        return any(de == from_state for de, _ in permitidas)
    return (from_state, target) in permitidas


def can_regress(role: str) -> bool:
    return role in ("admin", "test")


def can_cancel(role: str) -> bool:
    return role in ("admin", "test")


def can_restore(role: str) -> bool:
    return role in ("admin", "test")


def visible_groups(role: str) -> Tuple[str, ...]:
    """Quais dropdowns do rail o role enxerga (id usado em RAIL_GROUPS no JS)."""
    if role in ("admin", "test"):
        return ("comercial", "bernardo", "estoque", "logistica",
                "enquetes", "financeiro", "clientes")
    if role == "estoque":
        return ("estoque", "enquetes", "clientes")
    if role == "logistica":
        return ("logistica", "enquetes", "clientes")
    if role == "bernardo":
        return ("bernardo", "estoque", "logistica", "financeiro")
    if role == "brenda":
        return ("bernardo", "estoque", "logistica", "enquetes", "clientes")
    return ()
