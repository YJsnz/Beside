"""FAM-01 local account password credentials.

Trusted internal provisioning only: there is no public registration or
password-setting endpoint.  Passwords are stored only as PBKDF2-HMAC-SHA256
digests with a fresh random salt per credential and verified with a
constant-time comparison.  No plaintext password is ever persisted or logged.

All writes participate in a PostgreSQL transaction.  If the caller has already
opened a transaction, the operation is scoped by a savepoint and the caller
retains commit/rollback control.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from typing import NamedTuple

PBKDF2_ALGORITHM = "pbkdf2_sha256"
PBKDF2_HASH_NAME = "sha256"
PBKDF2_ITERATIONS = 600_000
MIN_ITERATIONS = 600_000
SALT_BYTES = 16
DIGEST_BYTES = 32
MAX_AUTH_SUBJECT_LENGTH = 256
MAX_PASSWORD_BYTES = 1024

# Fixed dummy values used to spend the same PBKDF2 work for unknown accounts or
# accounts without a password credential.
_DUMMY_SALT = b"\x00" * SALT_BYTES
_DUMMY_DIGEST = b"\x00" * DIGEST_BYTES


class PasswordCredentialError(ValueError):
    """Raised when trusted password provisioning input is invalid."""


class PasswordHash(NamedTuple):
    """Immutable stored representation of one hashed password credential."""

    algorithm: str
    iterations: int
    salt: bytes
    password_digest: bytes


def _password_bytes(value: object, *, allow_empty: bool = False) -> bytes:
    if not isinstance(value, str):
        raise PasswordCredentialError("password must be a string")
    if not allow_empty and value == "":
        raise PasswordCredentialError("password must be non-empty")
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise PasswordCredentialError("password is not valid UTF-8") from exc
    if len(encoded) > MAX_PASSWORD_BYTES:
        raise PasswordCredentialError("password is too long")
    return encoded


def _require_auth_subject(value: object) -> str:
    if not isinstance(value, str):
        raise PasswordCredentialError("auth_subject must be a string")
    if not value or not value.strip():
        raise PasswordCredentialError("auth_subject must be non-empty")
    if "\x00" in value:
        raise PasswordCredentialError("auth_subject contains invalid characters")
    if len(value) > MAX_AUTH_SUBJECT_LENGTH:
        raise PasswordCredentialError("auth_subject is too long")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise PasswordCredentialError("auth_subject is not valid UTF-8") from exc
    return value


def hash_password(
    password: object,
    *,
    iterations: int = PBKDF2_ITERATIONS,
) -> PasswordHash:
    """Derive a salted PBKDF2-HMAC-SHA256 password credential."""
    password_bytes = _password_bytes(password)
    if type(iterations) is not int or iterations < MIN_ITERATIONS:
        raise PasswordCredentialError(
            f"iterations must be at least {MIN_ITERATIONS}"
        )
    salt = secrets.token_bytes(SALT_BYTES)
    digest = hashlib.pbkdf2_hmac(
        PBKDF2_HASH_NAME,
        password_bytes,
        salt,
        iterations,
        dklen=DIGEST_BYTES,
    )
    return PasswordHash(
        algorithm=PBKDF2_ALGORITHM,
        iterations=iterations,
        salt=salt,
        password_digest=digest,
    )


def verify_password(password: object, credential: object) -> bool:
    """Verify a password against a stored credential in constant time."""
    if not isinstance(password, str):
        return False
    try:
        password_bytes = password.encode("utf-8")
    except UnicodeEncodeError:
        return False
    if len(password_bytes) > MAX_PASSWORD_BYTES:
        return False

    algorithm = getattr(credential, "algorithm", None)
    iterations = getattr(credential, "iterations", None)
    salt = getattr(credential, "salt", None)
    digest = getattr(credential, "password_digest", None)
    if (
        algorithm != PBKDF2_ALGORITHM
        or type(iterations) is not int
        or iterations < MIN_ITERATIONS
        or not isinstance(salt, (bytes, bytearray))
        or not isinstance(digest, (bytes, bytearray))
        or len(salt) < SALT_BYTES
        or len(digest) != DIGEST_BYTES
    ):
        return False

    computed = hashlib.pbkdf2_hmac(
        PBKDF2_HASH_NAME,
        password_bytes,
        bytes(salt),
        iterations,
        dklen=DIGEST_BYTES,
    )
    return hmac.compare_digest(computed, bytes(digest))


def verify_dummy_password(password: object) -> bool:
    """Spend one normal PBKDF2 verification for a missing/failed account.

    Always returns False.  Unknown accounts, accounts without a credential and
    disabled accounts take the same verification path as a wrong password.
    """
    if not isinstance(password, str):
        password_bytes = b""
    else:
        try:
            password_bytes = password.encode("utf-8")
        except UnicodeEncodeError:
            password_bytes = b""
    computed = hashlib.pbkdf2_hmac(
        PBKDF2_HASH_NAME,
        password_bytes,
        _DUMMY_SALT,
        PBKDF2_ITERATIONS,
        dklen=DIGEST_BYTES,
    )
    return hmac.compare_digest(computed, _DUMMY_DIGEST)


def set_account_password(conn, auth_subject: object, password: object) -> str:
    """Trusted internal account provisioning and password rotation.

    The account must already exist in ``accounts``; this function never creates
    accounts or exposes registration.  Setting a new password retires the
    previous credential row and revokes all existing application sessions for
    the account in the same transaction.  Returns the new credential id.
    """
    auth_subject = _require_auth_subject(auth_subject)
    credential = hash_password(password)
    credential_id = str(uuid.uuid4())

    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id
                FROM accounts
                WHERE auth_subject = %s
                FOR UPDATE
                """,
                (auth_subject,),
            )
            row = cur.fetchone()
            if row is None:
                raise PasswordCredentialError("account not found")
            account_id = row["id"] if isinstance(row, dict) else row[0]

            cur.execute(
                """
                UPDATE account_password_credentials
                SET retired_at = now()
                WHERE account_id = %s
                  AND retired_at IS NULL
                """,
                (account_id,),
            )
            cur.execute(
                """
                UPDATE app_sessions
                SET revoked_at = now()
                WHERE account_id = %s
                  AND revoked_at IS NULL
                """,
                (account_id,),
            )
            cur.execute(
                """
                INSERT INTO account_password_credentials
                    (id, account_id, algorithm, iterations, salt,
                     password_digest)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    credential_id,
                    account_id,
                    credential.algorithm,
                    credential.iterations,
                    credential.salt,
                    credential.password_digest,
                ),
            )

    return credential_id


# Internal aliases for readability at trusted call sites.
provision_account_password = set_account_password
set_password = set_account_password
hash_account_password = hash_password
