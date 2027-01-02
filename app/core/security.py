"""JWT + пароли (bcrypt). Токены: access (короткий) и refresh (долгий).

Плюс проверка «легаси»-паролей из старой базы: точный алгоритм старого сайта
неизвестен, поэтому пробуем самые распространённые варианты (sha256 с солью
в двух порядках, чистый sha256 и werkzeug-подобный pbkdf2). Угадали —
переписываем хэш на bcrypt и живём дальше.
"""
import hashlib
import hmac
import re
import uuid
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

from app.core.config import get_settings

ALGO = "HS256"

_PBKDF2_RE = re.compile(r"^pbkdf2:([^:]+):(\d+)(?:\$(.+))?\$([0-9a-fA-F]+)$")


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, hashed: str | None) -> bool:
    if not hashed:
        return False
    try:
        return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))
    except ValueError:
        return False


def verify_legacy_password(password: str, legacy_hash: str | None,
                           legacy_salt: str | None) -> bool:
    """Проверка пароля из старой базы (алгоритм старого сайта)."""
    if not legacy_hash:
        return False
    # werkzeug-подобный формат: pbkdf2:sha256:260000$salt$hexdigest
    m = _PBKDF2_RE.match(legacy_hash)
    if m:
        algo, iterations = m.group(1), int(m.group(2))
        salt = m.group(3) or legacy_salt or ""
        digest = m.group(4)
        calc = hashlib.pbkdf2_hmac(algo, password.encode(), salt.encode(), iterations)
        return hmac.compare_digest(calc.hex(), digest.lower())
    salt = legacy_salt or ""
    candidates = (
        hashlib.sha256(f"{salt}{password}".encode()).hexdigest(),
        hashlib.sha256(f"{password}{salt}".encode()).hexdigest(),
        hashlib.sha256(password.encode()).hexdigest(),
    )
    return any(hmac.compare_digest(c, legacy_hash.lower()) for c in candidates)


def _token(user_id: int, kind: str, ttl: timedelta, jti: str, ver: int = 0) -> str:
    cfg = get_settings()
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "kind": kind,  # access | refresh
        "jti": jti,
        "ver": ver,   # версия сессий: «выйти со всех устройств» поднимает
        "iat": int(now.timestamp()),
        "exp": int((now + ttl).timestamp()),
    }
    return jwt.encode(payload, cfg.secret_key, algorithm=ALGO)


def make_access_token(user_id: int, ver: int = 0) -> str:
    cfg = get_settings()
    return _token(user_id, "access", timedelta(minutes=cfg.access_token_ttl_min),
                  uuid.uuid4().hex, ver)


def make_refresh_token(user_id: int, ver: int = 0) -> str:
    cfg = get_settings()
    return _token(user_id, "refresh", timedelta(days=cfg.refresh_token_ttl_days),
                  uuid.uuid4().hex, ver)


def decode_token(token: str, expected_kind: str | None = None) -> dict:
    """Возвращает payload или бросает jwt.PyJWTError."""
    cfg = get_settings()
    payload = jwt.decode(token, cfg.secret_key, algorithms=[ALGO])
    if expected_kind and payload.get("kind") != expected_kind:
        raise jwt.InvalidTokenError("wrong token kind")
    return payload
