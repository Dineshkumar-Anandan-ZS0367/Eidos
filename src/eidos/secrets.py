"""Secrets entered in Admin (API keys), encrypted at rest with Fernet in the `app_secrets` table.

Encryption key:
- EIDOS_SECRET_KEY (environment or .env): a Fernet key (urlsafe base64, 32 bytes); any other text is used as a
  passphrase and stretched with SHA-256 into a Fernet key;
- otherwise `<storage root>/.secret_key`, generated on first use with mode 0600.
Losing the key makes the stored secrets unreadable (they read as missing, never as garbage).

A config row references a secret by NAME only (`model_providers.secret_ref`). lookup(ref) resolves it: the
encrypted `app_secrets` row of that name first (source "admin"), then env EIDOS_SECRET_<REF> (source "env").
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import Session

from eidos.db.models import AppSecret
from eidos.db.session import session_scope

log = logging.getLogger(__name__)
KEY_FILE_NAME = ".secret_key"


# ------------------------------------------------------------------------------------------------ env
def env_value(name: str) -> str | None:
    """os.environ, else the .env file that eidos.settings.Settings reads. Empty values count as unset."""
    v = os.environ.get(name)
    if v is None:
        from eidos.settings import Settings

        env_file = Settings.model_config.get("env_file")
        if env_file and Path(str(env_file)).is_file():
            from dotenv import dotenv_values

            v = dotenv_values(str(env_file)).get(name)
    v = (v or "").strip()
    return v or None


# ------------------------------------------------------------------------------------------------ key
def key_file() -> Path:
    from eidos.settings import get_settings

    return Path(get_settings().storage_root) / KEY_FILE_NAME


def _derive(text: str) -> bytes:
    raw = text.encode()
    try:
        if len(base64.urlsafe_b64decode(raw)) == 32:
            return raw
    except (ValueError, TypeError):
        pass
    return base64.urlsafe_b64encode(hashlib.sha256(raw).digest())


def _file_key(path: Path) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return path.read_bytes().strip()
    key = Fernet.generate_key()
    with os.fdopen(fd, "wb") as fh:
        fh.write(key)
    os.chmod(path, 0o600)
    log.info("generated secret key file %s", path)
    return key


def fernet() -> Fernet:
    env = env_value("EIDOS_SECRET_KEY")
    return Fernet(_derive(env) if env else _file_key(key_file()))


def encrypt(plain: str) -> str:
    return fernet().encrypt(plain.encode()).decode()


def decrypt(token: str) -> str | None:
    try:
        return fernet().decrypt(token.encode()).decode()
    except (InvalidToken, ValueError):
        log.warning("a stored secret cannot be decrypted with the current key (EIDOS_SECRET_KEY / %s)",
                    KEY_FILE_NAME)
        return None


# ------------------------------------------------------------------------------------------------ store
def _run(s: Session | None, fn):
    if s is not None:
        return fn(s)
    with session_scope() as sess:
        return fn(sess)


def set_secret(name: str, value: str, s: Session | None = None) -> None:
    token = encrypt(value)

    def q(sess):
        row = sess.get(AppSecret, name)
        if row is None:
            sess.add(AppSecret(name=name, ciphertext=token))
        else:
            row.ciphertext = token
        sess.flush()
    _run(s, q)


def get_secret(name: str | None, s: Session | None = None) -> str | None:
    if not name:
        return None

    def q(sess):
        row = sess.get(AppSecret, name)
        return decrypt(row.ciphertext) if row is not None else None
    return _run(s, q)


def has_secret(name: str | None, s: Session | None = None) -> bool:
    return bool(name) and _run(s, lambda sess: sess.get(AppSecret, name) is not None)


def delete_secret(name: str, s: Session | None = None) -> bool:
    def q(sess):
        row = sess.get(AppSecret, name)
        if row is None:
            return False
        sess.delete(row)
        sess.flush()
        return True
    return _run(s, q)


def lookup(ref: str | None, s: Session | None = None) -> tuple[str | None, str]:
    """(value, source) for a secret reference: app_secrets ("admin") > env EIDOS_SECRET_<REF> ("env") > none."""
    if not ref:
        return None, "none"
    try:
        v = get_secret(ref, s)
    except Exception as e:  # noqa: BLE001 - no database (CLI tools, tests): env only
        log.debug("app_secrets unavailable: %s", e)
        v = None
    if v:
        return v, "admin"
    v = env_value(f"EIDOS_SECRET_{ref.upper()}")
    return (v, "env") if v else (None, "none")
