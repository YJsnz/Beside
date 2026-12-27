-- PostgreSQL / Beside FAM-01 local account credentials and application sessions.
--
-- Passwords are never persisted in plaintext: each credential stores only a
-- PBKDF2-HMAC-SHA256 digest with its per-credential random salt and iteration
-- count.  Raw session tokens are never persisted either: only their SHA-256
-- digest is stored.  Each session is bound to exactly one application audience
-- (parent or teacher).  Retiring a password credential on password rotation
-- invalidates every session issued with the retired credential.
BEGIN;

CREATE TABLE account_password_credentials (
    id text PRIMARY KEY CHECK (btrim(id) <> ''),
    account_id text NOT NULL REFERENCES accounts(id),
    algorithm text NOT NULL CHECK (algorithm = 'pbkdf2_sha256'),
    iterations integer NOT NULL CHECK (iterations >= 600000),
    salt bytea NOT NULL CHECK (octet_length(salt) >= 16),
    password_digest bytea NOT NULL CHECK (octet_length(password_digest) = 32),
    created_at timestamptz NOT NULL DEFAULT now(),
    retired_at timestamptz,
    UNIQUE (id, account_id),
    CHECK (retired_at IS NULL OR retired_at >= created_at)
);

-- At most one current credential exists per account.  A retired credential is
-- never reactivated; a password rotation inserts a new credential row.
CREATE UNIQUE INDEX one_current_account_password
    ON account_password_credentials(account_id)
    WHERE retired_at IS NULL;
CREATE INDEX account_password_credentials_account
    ON account_password_credentials(account_id);

CREATE TABLE app_sessions (
    id text PRIMARY KEY CHECK (btrim(id) <> ''),
    account_id text NOT NULL REFERENCES accounts(id),
    password_credential_id text NOT NULL,
    application text NOT NULL CHECK (application IN ('parent', 'teacher')),
    token_digest text NOT NULL UNIQUE CHECK (token_digest ~ '^[0-9a-f]{64}$'),
    issued_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    FOREIGN KEY (password_credential_id, account_id)
        REFERENCES account_password_credentials(id, account_id),
    CHECK (revoked_at IS NULL OR revoked_at >= issued_at)
);
CREATE INDEX app_sessions_account ON app_sessions(account_id);
CREATE INDEX app_sessions_credential ON app_sessions(password_credential_id);

-- Disabling an account is terminal for its already-issued sessions.  Auth
-- queries also check accounts.disabled_at on every request; this trigger makes
-- the revocation explicit so re-enabling an account never revives old tokens.
CREATE FUNCTION revoke_app_sessions_on_account_disable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.disabled_at IS NULL AND NEW.disabled_at IS NOT NULL THEN
        UPDATE app_sessions
        SET revoked_at = now()
        WHERE account_id = NEW.id
          AND revoked_at IS NULL;
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER account_disable_revokes_app_sessions
    AFTER UPDATE OF disabled_at ON accounts
    FOR EACH ROW EXECUTE FUNCTION revoke_app_sessions_on_account_disable();

-- Failed-login throttling state keyed by a digest of (application, login name)
-- so unknown accounts are tracked exactly like existing accounts without
-- storing arbitrary attempted login names in clear text.
CREATE TABLE auth_login_attempts (
    login_key text PRIMARY KEY CHECK (login_key ~ '^[0-9a-f]{64}$'),
    failure_count integer NOT NULL DEFAULT 0 CHECK (failure_count >= 0),
    window_started_at timestamptz NOT NULL DEFAULT now(),
    locked_until timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX auth_login_attempts_locked ON auth_login_attempts(locked_until)
    WHERE locked_until IS NOT NULL;

COMMIT;
