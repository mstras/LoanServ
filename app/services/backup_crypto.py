"""Password protection for backups (.lsbackup files).

Layout:  MAGIC | uint32 header length | header JSON | chunk*
Header:  readable without the password (date, company, version — what the backup list shows), plus the scrypt
         salt and settings. It is authenticated: changing it makes decryption fail.
Chunk:   uint32 ciphertext length | AES-256-GCM(chunk). Nonce = 8 random header bytes + chunk counter; the
         associated data binds each chunk to the header, its position and whether it is the last one, so chunks
         can't be reordered, dropped or cut off without the restore noticing.
"""
from __future__ import annotations

import base64
import json
import os
import struct
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

MAGIC = b"LSBACKUP\x01\n"
CHUNK = 1 << 20
KDF = {"n": 2 ** 15, "r": 8, "p": 1}
MIN_PASSWORD = 10


class WrongPassword(Exception):
    pass


class Damaged(Exception):
    pass


def is_encrypted(path: Path) -> bool:
    with open(path, "rb") as f:
        return f.read(len(MAGIC)) == MAGIC


def _key(password: str, salt: bytes, kdf: dict) -> bytes:
    return Scrypt(salt=salt, length=32, n=kdf["n"], r=kdf["r"], p=kdf["p"]).derive(password.encode("utf-8"))


def read_header(path: Path) -> dict:
    with open(path, "rb") as f:
        return _header(f)[0]


def _header(f) -> tuple[dict, bytes]:
    if f.read(len(MAGIC)) != MAGIC:
        raise Damaged("not a password-protected backup")
    (n,) = struct.unpack(">I", f.read(4))
    if n > 1 << 20:
        raise Damaged("header too large")
    raw = f.read(n)
    try:
        return json.loads(raw), raw
    except ValueError as e:
        raise Damaged("unreadable header") from e


def encrypt_file(src: Path, dest: Path, password: str, public: dict):
    salt, prefix = os.urandom(16), os.urandom(8)
    header = {**public, "encryption": {"cipher": "AES-256-GCM", "kdf": "scrypt", **KDF,
                                        "salt": base64.b64encode(salt).decode(),
                                        "nonce_prefix": base64.b64encode(prefix).decode(), "chunk": CHUNK}}
    raw = json.dumps(header, separators=(",", ":")).encode()
    aes = AESGCM(_key(password, salt, KDF))
    size = src.stat().st_size
    with open(src, "rb") as fin, open(dest, "wb") as out:
        out.write(MAGIC + struct.pack(">I", len(raw)) + raw)
        i, done = 0, 0
        while True:
            block = fin.read(CHUNK)
            done += len(block)
            last = done >= size
            ct = aes.encrypt(prefix + struct.pack(">I", i), block, raw + struct.pack(">I?", i, last))
            out.write(struct.pack(">I", len(ct)) + ct)
            i += 1
            if last:
                break


def decrypt_file(src: Path, dest: Path, password: str) -> dict:
    with open(src, "rb") as f:
        header, raw = _header(f)
        enc = header.get("encryption") or {}
        try:
            salt = base64.b64decode(enc["salt"])
            prefix = base64.b64decode(enc["nonce_prefix"])
            kdf = {k: int(enc[k]) for k in ("n", "r", "p")}
        except (KeyError, ValueError) as e:
            raise Damaged("unreadable header") from e
        if (len(salt) < 16 or len(prefix) != 8
                or not (2 ** 14 <= kdf["n"] <= 2 ** 17) or (kdf["n"] & (kdf["n"] - 1)) != 0
                or not (1 <= kdf["r"] <= 16) or not (1 <= kdf["p"] <= 8)
                or 128 * kdf["n"] * kdf["r"] * kdf["p"] > 128 * 1024 * 1024):
            raise Damaged("unsupported settings")
        aes = AESGCM(_key(password, salt, kdf))
        i, last = 0, False
        with open(dest, "wb") as out:
            while not last:
                lb = f.read(4)
                if len(lb) < 4:
                    raise Damaged("the file is incomplete")
                (n,) = struct.unpack(">I", lb)
                if n > CHUNK + 64:
                    raise Damaged("damaged chunk")
                ct = f.read(n)
                if len(ct) < n:
                    raise Damaged("the file is incomplete")
                for flag in (False, True):
                    try:
                        out.write(aes.decrypt(prefix + struct.pack(">I", i), ct, raw + struct.pack(">I?", i, flag)))
                        last = flag
                        break
                    except InvalidTag:
                        continue
                else:
                    if i == 0:
                        raise WrongPassword("Wrong password for this backup")
                    raise Damaged("the file is damaged")
                i += 1
            if f.read(1):
                raise Damaged("unexpected data after the end")
    return header
