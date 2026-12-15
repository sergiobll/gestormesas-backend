import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

try:
    import jwt
except ImportError:
    jwt = None

PBKDF2_ITERATIONS = 260_000
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_HOURS = 24 * 7  # 7 dias para sesiones comodas en movil

_DEV_FALLBACK_SECRET = "dev_only_local_secret_change_in_render_env_vars_32chars"


def get_jwt_secret() -> str:
    env = os.getenv("ENVIRONMENT", "development").lower()
    secret = os.getenv("JWT_SECRET", "").strip()
    if env == "production":
        if len(secret) < 32:
            raise RuntimeError(
                "Falta la variable de entorno JWT_SECRET (minimo 32 caracteres) en modo production."
            )
        return secret
    return secret if len(secret) >= 16 else _DEV_FALLBACK_SECRET


def hash_password(password: str) -> str:
    """Hash seguro con PBKDF2-HMAC-SHA256 y salt aleatorio por usuario."""
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        PBKDF2_ITERATIONS,
    )
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verifica la contrasena en tiempo constante evitando ataques de temporizacion."""
    try:
        scheme, iter_str, salt, expected_hex = stored_hash.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        dk = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt.encode("utf-8"),
            iterations,
        )
        return hmac.compare_digest(dk.hex(), expected_hex)
    except Exception:
        return False


def create_access_token(
    id_usuario: int,
    rol: str,
    id_restaurante: Optional[int] = None,
) -> str:
    if jwt is None:
        raise RuntimeError("PyJWT no esta instalado. Ejecuta: pip install PyJWT")
    now = datetime.now(timezone.utc)
    payload: Dict[str, Any] = {
        "sub": str(id_usuario),
        "rol": rol.upper(),
        "id_restaurante": id_restaurante,
        "iat": now,
        "exp": now + timedelta(hours=JWT_EXPIRE_HOURS),
    }
    return jwt.encode(payload, get_jwt_secret(), algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> Dict[str, Any]:
    if jwt is None:
        raise RuntimeError("PyJWT no esta instalado.")
    return jwt.decode(token, get_jwt_secret(), algorithms=[JWT_ALGORITHM])
