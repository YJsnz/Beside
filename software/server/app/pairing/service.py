"""FAM-05 server-side time-limited pairing challenges.

Trusted internal operations only: there is no public claim endpoint in this
task.  Challenge issuance returns the 8-digit numeric short code and the
independent high-entropy private confirmation token exactly once in memory and
response; PostgreSQL stores only their digests.  The short-code digest is an
HMAC-SHA256 using a strong server-environment key and is bound to the challenge
id, so a database-only disclosure cannot be brute-forced offline without the
server key.  The confirmation token digest is a plain SHA-256 of a 256-bit
random token.

:func:`claim_pairing_code` is provided for the later FAM-06 flow.  It validates
the challenge state, expiry, failure budget and the supplied already-verified
family administrator membership inside one transaction, and on success only
sets ``claimed_by``.  It never creates a device binding and never marks local
device confirmation complete (``consumed_at`` remains NULL); FAM-06 must still
perform the device-side confirmation using the private token.

Wrong short codes increment the persisted failure counter and that increment is
committed even though the call reports failure.  When the call owns the
transaction (connection idle or autocommit) the increment commits before the
exception is raised; inside a caller-owned transaction the increment is kept in
the caller transaction/savepoint when the exception is caught, so callers must
not let an unrelated rollback discard it.  At five failures the challenge is
invalidated.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import math
import os
import re
import secrets
import uuid
from datetime import datetime, timedelta
from typing import NamedTuple

from psycopg.rows import dict_row

from .credentials import (
    FactoryCredentialError,
    FactoryPrincipal,
    authenticate_device_factory_credential,
    authenticate_factory_credential,
    create_factory_credential,
    issue_device_factory_credential,
    issue_factory_credential,
    provision_factory_credential,
    revoke_device_factory_credential,
    revoke_device_factory_credentials,
    revoke_factory_credential,
)

SHORT_CODE_DIGITS = 8
SHORT_CODE_LENGTH = 8
CHALLENGE_TTL_SECONDS = 120
MAX_PAIRING_FAILURES = 5
MAX_CHALLENGES_PER_WINDOW = 5
CHALLENGE_RATE_WINDOW_SECONDS = 300

# Primary environment variable.  Pairing-specific aliases are accepted so
# existing deployment conventions can supply the same strong key, but the key
# is always server-side configuration and is never accepted from a request.
HMAC_KEY_ENV = "PAIRING_CODE_HMAC_KEY"
CODE_HMAC_KEY_ENV = HMAC_KEY_ENV
PAIRING_CODE_HMAC_KEY_ENV = HMAC_KEY_ENV
_HMAC_KEY_ENV_NAMES = (
    "PAIRING_CODE_HMAC_KEY",
    "PAIRING_HMAC_KEY",
    "BESIDE_PAIRING_CODE_HMAC_KEY",
    "BESIDE_PAIRING_HMAC_KEY",
    "FAM05_PAIRING_HMAC_KEY",
    "PAIRING_CHALLENGE_HMAC_KEY",
    "PAIRING_CODE_HMAC_SECRET",
    "PAIRING_HMAC_SECRET",
    "BESIDE_PAIRING_HMAC_SECRET",
    "PAIRING_CODE_SECRET",
    "PAIRING_CODE_KEY",
    "BESIDE_PAIRING_CODE_KEY",
)
MIN_HMAC_KEY_BYTES = 32
_MAX_KEY_BYTES = 4096

_SAFE_ID = re.compile(r"[\x21-\x7e]{1,128}\Z", re.ASCII)
_SHORT_CODE_INPUT = re.compile(r"[0-9]{8}\Z", re.ASCII)
_TOKEN_BYTES = 32
_TOKEN_LENGTH = 43
_MAX_TOKEN_LENGTH = 1024
_CONFIRMATION_TOKEN_PATTERN = re.compile(
    rf"[A-Za-z0-9_-]{{{_TOKEN_LENGTH}}}\Z", re.ASCII
)

# Fixed domain-separation purpose for the deterministic device credential
# derived from a pairing challenge's private confirmation token.  Only the
# SHA-256 digest of the derived token is stored in device_credentials.
DEVICE_TOKEN_PURPOSE = "beside-pairing-device-token:v1"
DEVICE_CREDENTIAL_TTL_SECONDS = 30 * 24 * 60 * 60


class PairingError(Exception):
    """Base class for sanitized pairing operation failures."""


class InvalidPairingInput(PairingError, ValueError):
    """Raised when pairing input fails strict length/format validation."""


class PairingConfigurationError(PairingError):
    """Raised when the server HMAC key is missing or not strong enough."""


class MissingPairingKey(PairingConfigurationError):
    """Raised when no usable pairing HMAC key is configured."""


class DeviceNotPairable(PairingError):
    """Raised when a device is missing, not ready, or already bound."""


class PairingRateLimited(PairingError):
    """Raised when the per-device issuance window is exhausted."""

    def __init__(self, retry_after: object = 1) -> None:
        try:
            retry_after_int = int(math.ceil(float(retry_after)))
        except (TypeError, ValueError, OverflowError):
            retry_after_int = 1
        self.retry_after = max(1, retry_after_int)
        super().__init__("pairing requests are rate limited")


class InvalidPairingCode(PairingError):
    """Raised when the short code does not match the live challenge."""


class PairingChallengeExpired(PairingError):
    """Raised when the challenge expiry has passed."""


class PairingChallengeAlreadyClaimed(PairingError):
    """Raised when a challenge was already claimed by an administrator."""


class PairingChallengeInvalidated(PairingError):
    """Raised when a superseded challenge is no longer usable."""


class PairingChallengeExhausted(PairingError):
    """Raised when five wrong codes invalidated the challenge."""


class PairingChallengeNotFound(PairingError):
    """Raised when no live pairing challenge exists for the device."""


class InvalidFamilyAdmin(PairingError):
    """Raised when the supplied family member is not an effective administrator."""


class PairingChallengeNotClaimed(PairingError):
    """Raised when device confirmation runs before an administrator claim."""


class InvalidConfirmationToken(PairingError):
    """Raised when the private confirmation token does not match the challenge."""


class PairingConfirmationUnavailable(PairingError):
    """Raised when a consumed challenge cannot safely replay its credential.

    This covers a missing completion mapping, an unbound binding, a revoked or
    expired device credential, or a mismatched derived credential digest.  Such
    state is terminal for that challenge: no credential is returned and no
    binding or credential is recreated.
    """


class PairingChallengeSecret(NamedTuple):
    """One-time secret material returned to the authenticated device."""

    challenge_id: str
    device_id: str
    code: str
    expires_at: datetime
    confirmation_token: str

    @property
    def short_code(self) -> str:
        return self.code

    @property
    def pairing_code(self) -> str:
        return self.code

    @property
    def private_confirmation_token(self) -> str:
        return self.confirmation_token

    @property
    def private_token(self) -> str:
        return self.confirmation_token


# Shorter conventional name at call sites.
PairingChallenge = PairingChallengeSecret


class PairingClaimResult(NamedTuple):
    """Successful claim result for FAM-06 local-confirmation continuation."""

    challenge_id: str
    device_id: str
    family_id: str
    admin_member_id: str

    @property
    def claimed_by(self) -> str:
        return self.admin_member_id


class PairingConfirmationResult(NamedTuple):
    """Successful device confirmation result.

    The same challenge and private token always derive the same device token,
    so a retry after a lost response returns this same binding/credential
    result without creating another binding or credential.
    """

    challenge_id: str
    device_id: str
    binding_id: str
    family_id: str
    credential_id: str
    device_token: str
    expires_at: datetime
    replayed: bool = False


def _require_id(value: object, field: str) -> str:
    if type(value) is not str:
        raise InvalidPairingInput(f"{field} must be a string")
    if _SAFE_ID.fullmatch(value) is None:
        raise InvalidPairingInput(f"{field} is invalid")
    return value


def _require_short_code_input(value: object) -> str:
    if type(value) is not str:
        raise InvalidPairingInput("code must be a string")
    if len(value) > SHORT_CODE_LENGTH:
        raise InvalidPairingInput("code is too long")
    if _SHORT_CODE_INPUT.fullmatch(value) is None:
        raise InvalidPairingInput("code must be 8 digits")
    return value


def load_code_hmac_key() -> bytes:
    """Load and validate the server-side pairing HMAC key.

    The key must be explicitly configured in the server environment and be at
    least 32 bytes of UTF-8 key material.  Missing, blank, non-UTF-8, overlong
    or short values reject service; the value is never included in errors or
    logs.
    """

    for name in _HMAC_KEY_ENV_NAMES:
        if name not in os.environ:
            continue
        raw = os.environ.get(name)
        if not isinstance(raw, str) or not raw.strip():
            raise MissingPairingKey("pairing HMAC key is not configured")
        try:
            key = raw.encode("utf-8")
        except UnicodeEncodeError:
            raise MissingPairingKey("pairing HMAC key is invalid") from None
        if len(key) > _MAX_KEY_BYTES:
            raise MissingPairingKey("pairing HMAC key is invalid")
        if len(key) < MIN_HMAC_KEY_BYTES:
            raise MissingPairingKey("pairing HMAC key is too weak")
        return key
    raise MissingPairingKey("pairing HMAC key is not configured")


def compute_pairing_code_digest(
    challenge_id: object,
    code: object,
    *,
    key: bytes | None = None,
) -> str:
    """Return the HMAC-SHA256 digest binding a short code to a challenge id."""

    if type(challenge_id) is not str or not challenge_id or len(challenge_id) > 128:
        raise InvalidPairingInput("challenge_id is invalid")
    if type(code) is not str:
        raise InvalidPairingInput("code must be a string")
    try:
        challenge_bytes = challenge_id.encode("utf-8")
        code_bytes = code.encode("ascii")
    except UnicodeEncodeError:
        raise InvalidPairingInput("code is invalid") from None
    if key is None:
        key = load_code_hmac_key()
    if not isinstance(key, (bytes, bytearray)) or len(key) < MIN_HMAC_KEY_BYTES:
        raise PairingConfigurationError("pairing HMAC key is too weak")
    material = (
        b"beside-pairing-code:v1\x00"
        + challenge_bytes
        + b"\x00"
        + code_bytes
    )
    return hmac.new(bytes(key), material, hashlib.sha256).hexdigest()


def verify_pairing_code_digest(
    challenge_id: object,
    code: object,
    stored_digest: object,
    *,
    key: bytes | None = None,
) -> bool:
    """Constant-time verification of a stored HMAC short-code digest."""

    if type(stored_digest) is not str or len(stored_digest) != 64:
        return False
    try:
        expected = compute_pairing_code_digest(challenge_id, code, key=key)
    except PairingError:
        raise
    return hmac.compare_digest(stored_digest, expected)


def compute_confirmation_token_digest(token: object) -> str:
    """Return the SHA-256 digest stored for a private confirmation token."""

    if type(token) is not str:
        raise InvalidPairingInput("confirmation token must be a string")
    if len(token) > _MAX_TOKEN_LENGTH:
        raise InvalidPairingInput("confirmation token is too long")
    try:
        encoded = token.encode("utf-8")
    except UnicodeEncodeError:
        raise InvalidPairingInput("confirmation token is invalid") from None
    return hashlib.sha256(encoded).hexdigest()


def validate_confirmation_token(token: object) -> str:
    """Validate a private confirmation token supplied to device confirmation."""

    if type(token) is not str:
        raise InvalidPairingInput("confirmation token must be a string")
    if len(token) != _TOKEN_LENGTH:
        raise InvalidPairingInput("confirmation token is invalid")
    if _CONFIRMATION_TOKEN_PATTERN.fullmatch(token) is None:
        raise InvalidPairingInput("confirmation token is invalid")
    return token


def derive_device_token(
    confirmation_token: object,
    challenge_id: object,
) -> str:
    """Derive the deterministic 43-character device credential token.

    HMAC-SHA256 uses the high-entropy private confirmation token as the key
    and a fixed purpose label plus the challenge id as the message.  The
    32-byte digest is encoded as unpadded base64url (43 ASCII characters).
    """

    confirmation_token = validate_confirmation_token(confirmation_token)
    challenge_id = _require_id(challenge_id, "challenge_id")
    message = (
        DEVICE_TOKEN_PURPOSE.encode("ascii")
        + b"\x00"
        + challenge_id.encode("utf-8")
    )
    digest = hmac.new(
        confirmation_token.encode("ascii"), message, hashlib.sha256
    ).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def compute_device_token_digest(token: object) -> str:
    """Return the SHA-256 digest persisted for a derived device token."""

    if type(token) is not str:
        raise InvalidPairingInput("device token must be a string")
    if len(token) > _MAX_TOKEN_LENGTH:
        raise InvalidPairingInput("device token is too long")
    try:
        encoded = token.encode("utf-8")
    except UnicodeEncodeError:
        raise InvalidPairingInput("device token is invalid") from None
    return hashlib.sha256(encoded).hexdigest()


def _generate_short_code() -> str:
    # secrets.randbelow is uniform and preserves leading zeroes via formatting.
    return f"{secrets.randbelow(10 ** SHORT_CODE_DIGITS):0{SHORT_CODE_DIGITS}d}"


def _generate_confirmation_token() -> str:
    return secrets.token_urlsafe(_TOKEN_BYTES)


def issue_pairing_challenge(
    conn,
    device_id: object,
) -> PairingChallengeSecret:
    """Create a time-limited challenge for an authenticated ready unbound device.

    Locks the device row first, then validates ready state and absence of an
    active binding, enforces the per-device issuance rate window, invalidates
    any prior live challenge, and inserts the new challenge.  The short code
    and private confirmation token are returned once and never stored raw.
    """

    device_id = _require_id(device_id, "device_id")
    hmac_key = load_code_hmac_key()

    challenge_id = str(uuid.uuid4())
    code = _generate_short_code()
    confirmation_token = _generate_confirmation_token()
    code_digest = compute_pairing_code_digest(
        challenge_id, code, key=hmac_key
    )
    confirmation_digest = compute_confirmation_token_digest(
        confirmation_token
    )

    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT id, state
                FROM devices
                WHERE id = %s
                FOR UPDATE
                """,
                (device_id,),
            )
            device = cur.fetchone()
            if device is None or device["state"] != "ready":
                raise DeviceNotPairable()

            cur.execute(
                """
                SELECT 1
                FROM device_bindings
                WHERE device_id = %s
                  AND ended_at IS NULL
                LIMIT 1
                """,
                (device_id,),
            )
            if cur.fetchone() is not None:
                raise DeviceNotPairable()

            # Clock time is read only after the device row lock is held.
            # now() is transaction-start time, so a caller-owned long or
            # lock-waiting transaction would otherwise compute the window and
            # timestamps from a stale instant.
            cur.execute("SELECT clock_timestamp() AS db_now")
            db_now = cur.fetchone()["db_now"]

            cur.execute(
                """
                SELECT count(*) AS recent_count,
                       min(created_at) AS oldest_recent
                FROM pairing_challenges
                WHERE device_id = %s
                  AND created_at > %s - make_interval(
                      secs => %s::double precision)
                """,
                (device_id, db_now, CHALLENGE_RATE_WINDOW_SECONDS),
            )
            rate = cur.fetchone()
            if int(rate["recent_count"]) >= MAX_CHALLENGES_PER_WINDOW:
                oldest = rate["oldest_recent"]
                if oldest is None:
                    retry_after = 1
                else:
                    remaining = (
                        oldest
                        + timedelta(seconds=CHALLENGE_RATE_WINDOW_SECONDS)
                        - db_now
                    )
                    retry_after = max(
                        1, math.ceil(remaining.total_seconds())
                    )
                raise PairingRateLimited(retry_after)

            # A new request always supersedes every prior live challenge for
            # this device, including a previously claimed one waiting for
            # FAM-06 local confirmation.
            cur.execute(
                """
                UPDATE pairing_challenges
                SET invalidated_at = %s
                WHERE device_id = %s
                  AND invalidated_at IS NULL
                  AND consumed_at IS NULL
                """,
                (db_now, device_id),
            )

            cur.execute(
                """
                INSERT INTO pairing_challenges (
                    id, device_id, code_digest,
                    confirmation_token_digest, expires_at,
                    failures, created_at, invalidated_at
                )
                VALUES (
                    %s, %s, %s, %s,
                    %s + make_interval(secs => %s::double precision),
                    0, %s, NULL
                )
                RETURNING expires_at
                """,
                (
                    challenge_id,
                    device_id,
                    code_digest,
                    confirmation_digest,
                    db_now,
                    CHALLENGE_TTL_SECONDS,
                    db_now,
                ),
            )
            inserted = cur.fetchone()

    return PairingChallengeSecret(
        challenge_id=challenge_id,
        device_id=device_id,
        code=code,
        expires_at=inserted["expires_at"],
        confirmation_token=confirmation_token,
    )


def _lock_effective_family_admin(cur, admin_member_id: str):
    """Validate and lock an effective family administrator.

    Lock order matches existing family operations: account first, then family,
    then the family member row.  The member is re-read under shared locks so a
    concurrent member end or account disable serializes with the claim.
    """

    cur.execute(
        """
        SELECT account_id, family_id
        FROM family_members
        WHERE id = %s
        """,
        (admin_member_id,),
    )
    hint = cur.fetchone()
    if hint is None:
        raise InvalidFamilyAdmin()

    cur.execute(
        """
        SELECT id
        FROM accounts
        WHERE id = %s
          AND disabled_at IS NULL
        FOR SHARE
        """,
        (hint["account_id"],),
    )
    if cur.fetchone() is None:
        raise InvalidFamilyAdmin()

    cur.execute(
        """
        SELECT id
        FROM families
        WHERE id = %s
        FOR SHARE
        """,
        (hint["family_id"],),
    )
    if cur.fetchone() is None:
        raise InvalidFamilyAdmin()

    cur.execute(
        """
        SELECT id, account_id, family_id, is_admin, ended_at
        FROM family_members
        WHERE id = %s
        FOR SHARE
        """,
        (admin_member_id,),
    )
    member = cur.fetchone()
    if (
        member is None
        or not member["is_admin"]
        or member["ended_at"] is not None
        or member["account_id"] != hint["account_id"]
        or member["family_id"] != hint["family_id"]
    ):
        raise InvalidFamilyAdmin()
    return member


def claim_pairing_code(
    conn,
    device_id: object,
    code: object,
    admin_member_id: object,
) -> PairingClaimResult:
    """Claim one live challenge for a verified effective family administrator.

    Lock order is: account, family, family member (all shared), device
    (exclusive), then the live challenge row (exclusive).  This matches the
    device row lock order used by issuance and binding creation and the
    family/member parent-before-child order.

    On success only ``claimed_by`` is set.  No binding is created and
    ``consumed_at`` stays NULL so FAM-06 still has to complete the device-side
    local confirmation with the private token.  A retry, another administrator
    or a superseded/expired/exhausted challenge fails.  A wrong short code
    increments and commits the failure counter (invalidating the challenge on
    the fifth failure) before :class:`InvalidPairingCode` is raised.
    """

    device_id = _require_id(device_id, "device_id")
    admin_member_id = _require_id(admin_member_id, "admin_member_id")
    code = _require_short_code_input(code)
    hmac_key = load_code_hmac_key()

    pending_error: PairingError | None = None
    result: PairingClaimResult | None = None

    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            member = _lock_effective_family_admin(cur, admin_member_id)

            cur.execute(
                """
                SELECT id, state
                FROM devices
                WHERE id = %s
                FOR UPDATE
                """,
                (device_id,),
            )
            device = cur.fetchone()
            if device is None or device["state"] != "ready":
                raise DeviceNotPairable()

            cur.execute(
                """
                SELECT 1
                FROM device_bindings
                WHERE device_id = %s
                  AND ended_at IS NULL
                LIMIT 1
                """,
                (device_id,),
            )
            if cur.fetchone() is not None:
                raise DeviceNotPairable()

            cur.execute(
                """
                SELECT id,
                       device_id,
                       code_digest,
                       expires_at,
                       failures,
                       claimed_by,
                       consumed_at,
                       invalidated_at
                FROM pairing_challenges
                WHERE device_id = %s
                  AND invalidated_at IS NULL
                  AND consumed_at IS NULL
                ORDER BY created_at DESC, id DESC
                LIMIT 1
                FOR UPDATE
                """,
                (device_id,),
            )
            challenge = cur.fetchone()

            if challenge is None:
                raise PairingChallengeNotFound()

            # Read the wall clock only after the challenge row lock is held.
            # now() would remain pinned to transaction start, so a claim made
            # in a long or lock-waiting transaction could accept a challenge
            # that has since expired.
            cur.execute("SELECT clock_timestamp() AS db_now")
            db_now = cur.fetchone()["db_now"]

            if challenge["claimed_by"] is not None:
                raise PairingChallengeAlreadyClaimed()

            failures = int(challenge["failures"])
            if failures >= MAX_PAIRING_FAILURES:
                raise PairingChallengeExhausted()
            if challenge["expires_at"] <= db_now:
                raise PairingChallengeExpired()

            stored_digest = challenge["code_digest"]
            computed_digest = compute_pairing_code_digest(
                challenge["id"], code, key=hmac_key
            )
            code_matches = (
                isinstance(stored_digest, str)
                and hmac.compare_digest(stored_digest, computed_digest)
            )

            if not code_matches:
                new_failures = failures + 1
                if new_failures >= MAX_PAIRING_FAILURES:
                    cur.execute(
                        """
                        UPDATE pairing_challenges
                        SET failures = %s,
                            invalidated_at = clock_timestamp()
                        WHERE id = %s
                        """,
                        (new_failures, challenge["id"]),
                    )
                else:
                    cur.execute(
                        """
                        UPDATE pairing_challenges
                        SET failures = %s
                        WHERE id = %s
                        """,
                        (new_failures, challenge["id"]),
                    )
                # Defer the exception until after the transaction/savepoint
                # exits normally so the failure count is committed by a
                # standalone call rather than rolled back.
                pending_error = InvalidPairingCode()
            else:
                cur.execute(
                    """
                    UPDATE pairing_challenges
                    SET claimed_by = %s
                    WHERE id = %s
                      AND claimed_by IS NULL
                      AND consumed_at IS NULL
                      AND invalidated_at IS NULL
                      AND failures < %s
                      AND expires_at > clock_timestamp()
                    """,
                    (
                        admin_member_id,
                        challenge["id"],
                        MAX_PAIRING_FAILURES,
                    ),
                )
                if cur.rowcount != 1:
                    pending_error = PairingChallengeAlreadyClaimed()
                else:
                    result = PairingClaimResult(
                        challenge_id=challenge["id"],
                        device_id=device_id,
                        family_id=member["family_id"],
                        admin_member_id=admin_member_id,
                    )

    if pending_error is not None:
        raise pending_error
    if result is None:
        raise PairingError("pairing claim produced no outcome")
    return result


def confirm_pairing_challenge(
    conn,
    device_id: object,
    challenge_id: object,
    confirmation_token: object,
) -> PairingConfirmationResult:
    """Atomically consume a claimed challenge and bind the device.

    The authenticated factory device identity is supplied by the caller and
    must own the challenge.  Lock order matches the existing claim flow:
    account, family, family member (all shared), device (exclusive), then the
    challenge row (exclusive).  Authentication is performed in the same
    transaction by the caller.

    A fresh confirmation requires an effective claimed administrator, a ready
    device, no active binding, an unclaimed-failure/expiry-valid challenge and
    the correct private token.  It sets ``consumed_at``, inserts exactly one
    binding, one credential and one completion mapping row.

    Replaying the same challenge and private token after the challenge was
    consumed returns the same binding and credential only while the admin,
    device, binding and credential are still valid.  The replay query takes
    shared row locks on the existing binding and credential while the device
    row lock is held, then re-reads the wall clock, so a concurrent revocation
    or unbind either commits before the replay (making it unavailable) or
    waits for the replay transaction to finish.  Revoked credentials, ended
    bindings, invalid admins or a wrong private token never return credential
    material and never recreate a binding or credential.
    """

    device_id = _require_id(device_id, "device_id")
    challenge_id = _require_id(challenge_id, "challenge_id")
    confirmation_token = validate_confirmation_token(confirmation_token)
    expected_confirmation_digest = compute_confirmation_token_digest(
        confirmation_token
    )
    device_token = derive_device_token(confirmation_token, challenge_id)
    device_token_digest = compute_device_token_digest(device_token)

    result: PairingConfirmationResult | None = None

    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            # Read only a hint of the challenge first to learn the claimed
            # administrator.  No lock is taken here; the row is fully
            # revalidated under lock after the device lock below.
            cur.execute(
                """
                SELECT id, device_id, claimed_by
                FROM pairing_challenges
                WHERE id = %s
                """,
                (challenge_id,),
            )
            hint = cur.fetchone()
            if hint is None or hint["device_id"] != device_id:
                raise PairingChallengeNotFound()
            if hint["claimed_by"] is None:
                raise PairingChallengeNotClaimed()

            member = _lock_effective_family_admin(cur, hint["claimed_by"])

            cur.execute(
                """
                SELECT id, state
                FROM devices
                WHERE id = %s
                FOR UPDATE
                """,
                (device_id,),
            )
            device = cur.fetchone()
            if device is None or device["state"] != "ready":
                raise DeviceNotPairable()

            cur.execute(
                """
                SELECT id,
                       device_id,
                       confirmation_token_digest,
                       expires_at,
                       failures,
                       claimed_by,
                       consumed_at,
                       invalidated_at
                FROM pairing_challenges
                WHERE id = %s
                  AND device_id = %s
                FOR UPDATE
                """,
                (challenge_id, device_id),
            )
            challenge = cur.fetchone()
            if challenge is None:
                raise PairingChallengeNotFound()
            if challenge["claimed_by"] is None:
                raise PairingChallengeNotClaimed()
            if challenge["claimed_by"] != member["id"]:
                raise InvalidFamilyAdmin()
            if challenge["invalidated_at"] is not None:
                raise PairingChallengeInvalidated()
            if int(challenge["failures"]) >= MAX_PAIRING_FAILURES:
                raise PairingChallengeExhausted()

            stored_digest = challenge["confirmation_token_digest"]
            token_matches = (
                isinstance(stored_digest, str)
                and hmac.compare_digest(
                    stored_digest, expected_confirmation_digest
                )
            )
            if not token_matches:
                raise InvalidConfirmationToken()

            # Wall clock is read only after the account/family/member shared
            # locks and the device/challenge exclusive locks are held.  now()
            # would be pinned to transaction start and could accept an expired
            # challenge after a lock wait.
            cur.execute("SELECT clock_timestamp() AS db_now")
            db_now = cur.fetchone()["db_now"]

            if challenge["consumed_at"] is not None:
                # Idempotent replay path.  Never insert or repair any row; the
                # stored completion must still point at a valid active binding
                # and credential for the same effective admin/device.
                cur.execute(
                    """
                    SELECT m.binding_id,
                           m.credential_id,
                           b.device_id AS binding_device_id,
                           b.family_id AS binding_family_id,
                           b.ended_at AS binding_ended_at,
                           c.device_id AS credential_device_id,
                           c.binding_id AS credential_binding_id,
                           c.token_digest,
                           c.revoked_at AS credential_revoked_at,
                           c.expires_at AS credential_expires_at
                    FROM pairing_confirmations AS m
                    JOIN device_bindings AS b
                      ON b.id = m.binding_id
                    JOIN device_credentials AS c
                      ON c.id = m.credential_id
                    WHERE m.challenge_id = %s
                    FOR SHARE OF b, c
                    """,
                    (challenge_id,),
                )
                replay = cur.fetchone()
                if replay is None:
                    raise PairingConfirmationUnavailable()
                # Read the wall clock only after the binding and credential
                # shared row locks are held, so a lock wait observes a
                # concurrent revocation/unbind or an elapsed expiry.
                cur.execute("SELECT clock_timestamp() AS db_now")
                replay_now = cur.fetchone()["db_now"]
                if (
                    replay["binding_device_id"] != device_id
                    or replay["binding_family_id"] != member["family_id"]
                    or replay["binding_ended_at"] is not None
                    or replay["credential_device_id"] != device_id
                    or replay["credential_binding_id"] != replay["binding_id"]
                    or replay["credential_revoked_at"] is not None
                    or replay["credential_expires_at"] <= replay_now
                ):
                    raise PairingConfirmationUnavailable()
                if not isinstance(replay["token_digest"], str) or not (
                    hmac.compare_digest(
                        replay["token_digest"], device_token_digest
                    )
                ):
                    raise PairingConfirmationUnavailable()
                result = PairingConfirmationResult(
                    challenge_id=challenge_id,
                    device_id=device_id,
                    binding_id=replay["binding_id"],
                    family_id=member["family_id"],
                    credential_id=replay["credential_id"],
                    device_token=device_token,
                    expires_at=replay["credential_expires_at"],
                    replayed=True,
                )
            else:
                if challenge["expires_at"] <= db_now:
                    raise PairingChallengeExpired()

                cur.execute(
                    """
                    SELECT 1
                    FROM device_bindings
                    WHERE device_id = %s
                      AND ended_at IS NULL
                    LIMIT 1
                    """,
                    (device_id,),
                )
                if cur.fetchone() is not None:
                    raise DeviceNotPairable()

                cur.execute(
                    """
                    UPDATE pairing_challenges
                    SET consumed_at = %s
                    WHERE id = %s
                      AND device_id = %s
                      AND claimed_by = %s
                      AND consumed_at IS NULL
                      AND invalidated_at IS NULL
                      AND failures < %s
                      AND expires_at > %s
                    """,
                    (
                        db_now,
                        challenge_id,
                        device_id,
                        member["id"],
                        MAX_PAIRING_FAILURES,
                        db_now,
                    ),
                )
                if cur.rowcount != 1:
                    raise PairingChallengeAlreadyClaimed()

                binding_id = str(uuid.uuid4())
                credential_id = str(uuid.uuid4())
                credential_expires_at = db_now + timedelta(
                    seconds=DEVICE_CREDENTIAL_TTL_SECONDS
                )

                cur.execute(
                    """
                    INSERT INTO device_bindings
                        (id, device_id, family_id, bound_at, ended_at)
                    VALUES (%s, %s, %s, %s, NULL)
                    """,
                    (
                        binding_id,
                        device_id,
                        member["family_id"],
                        db_now,
                    ),
                )
                cur.execute(
                    """
                    INSERT INTO device_credentials
                        (id, device_id, binding_id, token_digest,
                         issued_at, expires_at, revoked_at)
                    VALUES (%s, %s, %s, %s, %s, %s, NULL)
                    """,
                    (
                        credential_id,
                        device_id,
                        binding_id,
                        device_token_digest,
                        db_now,
                        credential_expires_at,
                    ),
                )
                cur.execute(
                    """
                    INSERT INTO pairing_confirmations
                        (challenge_id, binding_id, credential_id, created_at)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (
                        challenge_id,
                        binding_id,
                        credential_id,
                        db_now,
                    ),
                )
                result = PairingConfirmationResult(
                    challenge_id=challenge_id,
                    device_id=device_id,
                    binding_id=binding_id,
                    family_id=member["family_id"],
                    credential_id=credential_id,
                    device_token=device_token,
                    expires_at=credential_expires_at,
                    replayed=False,
                )

    if result is None:
        raise PairingError("pairing confirmation produced no outcome")
    return result


# Internal aliases for readability at call sites.
create_pairing_challenge = issue_pairing_challenge
request_pairing_challenge = issue_pairing_challenge
claim_pairing = claim_pairing_code
claim_pairing_challenge = claim_pairing_code
confirm_pairing = confirm_pairing_challenge
confirm_pairing_code = confirm_pairing_challenge
confirm_pairing_device = confirm_pairing_challenge
complete_pairing_challenge = confirm_pairing_challenge
derive_device_credential_token = derive_device_token
pairing_device_token = derive_device_token
invalid_private_token = InvalidConfirmationToken
pairing_not_claimed = PairingChallengeNotClaimed
pairing_code_digest = compute_pairing_code_digest
pairing_code_hmac_digest = compute_pairing_code_digest
