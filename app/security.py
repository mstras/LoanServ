import base64
import hashlib
import secrets

import bcrypt
from cryptography.fernet import Fernet

from . import config


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


def check_password(pw: str, hashed: str) -> bool:
    if not hashed:
        return False
    try:
        return bcrypt.checkpw(pw.encode(), hashed.encode())
    except ValueError:
        return False


def _fernet_key() -> str:
    key = config.ENCRYPTION_KEY
    if not key:
        key = base64.urlsafe_b64encode(hashlib.sha256(("enc:" + config.SECRET_KEY).encode()).digest()).decode()
    return key


def _fernet() -> Fernet:
    return Fernet(_fernet_key().encode())


def key_fingerprint() -> str:
    """Short, stable ID of the encryption key: SHA-256 of the raw 32-byte Fernet key (signing + encryption halves)."""
    return hashlib.sha256(base64.urlsafe_b64decode(_fernet_key().encode())).hexdigest()[:16]


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode() if value else ""


def decrypt(value: str) -> str:
    return _fernet().decrypt(value.encode()).decode() if value else ""


def token() -> str:
    return secrets.token_urlsafe(32)
