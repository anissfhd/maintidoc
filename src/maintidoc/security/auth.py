"""Mots de passe (Argon2) et jetons d'accès (JWT signés HS256)."""

from __future__ import annotations

import time
from dataclasses import dataclass

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_ISSUER = "maintidoc"
_hasher = PasswordHasher()
# Vérifié quand le compte n'existe pas, pour que la durée ne révèle pas les identifiants valides.
_DUMMY_HASH = _hasher.hash("compte-inexistant")


@dataclass(frozen=True)
class Identity:
    username: str
    role: str
    channel: str = "web"


class InvalidToken(Exception):
    pass


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, stored: str | None) -> bool:
    try:
        return _hasher.verify(stored or _DUMMY_HASH, password) and stored is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def create_token(identity: Identity, secret: str, minutes: int) -> str:
    now = int(time.time())
    claims = {
        "iss": _ISSUER,
        "sub": identity.username,
        "role": identity.role,
        "channel": identity.channel,
        "iat": now,
        "exp": now + minutes * 60,
    }
    return jwt.encode(claims, secret, algorithm="HS256")


def read_token(token: str, secret: str) -> Identity:
    try:
        claims = jwt.decode(
            token, secret, algorithms=["HS256"], issuer=_ISSUER, options={"require": ["exp", "sub", "iss"]}
        )
    except jwt.PyJWTError as exc:
        raise InvalidToken(str(exc)) from exc
    return Identity(claims["sub"], claims.get("role", ""), claims.get("channel", "web"))
