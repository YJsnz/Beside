-- PostgreSQL / Beside SYNC-10 explicit per-profile free-reading pack grants.
--
-- A grant authorizes one active device profile to start free reading sessions
-- for one exact story pack.  Grants are never reactivated in place: revoking
-- ends a grant row, and a later grant uses a new id.  There is deliberately no
-- public issuance endpoint; trusted server-side functions are the only issuance
-- and revocation interface.
BEGIN;

CREATE TABLE device_pack_grants (
    id text PRIMARY KEY,
    profile_id text NOT NULL REFERENCES device_profiles(id),
    pack_id text NOT NULL REFERENCES story_packs(id),
    granted_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz,
    UNIQUE (id, profile_id, pack_id),
    CHECK (revoked_at IS NULL OR revoked_at >= granted_at)
);

-- At most one live grant exists for a profile/pack pair.  A revoked row does
-- not block issuing a fresh grant with a new id.
CREATE UNIQUE INDEX one_active_device_pack_grant
    ON device_pack_grants(profile_id, pack_id)
    WHERE revoked_at IS NULL;
CREATE INDEX device_pack_grants_profile
    ON device_pack_grants(profile_id, pack_id);
CREATE INDEX device_pack_grants_pack
    ON device_pack_grants(pack_id);

-- Revoked grants are terminal and a grant's identity/scope cannot be moved to
-- another profile or pack.  Reactivation requires issuing a new grant id.
CREATE FUNCTION prevent_device_pack_grant_reactivation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.revoked_at IS NOT NULL THEN
        RAISE EXCEPTION 'revoked device pack grant cannot change'
            USING ERRCODE = '23514';
    END IF;
    IF NEW.id IS DISTINCT FROM OLD.id
       OR NEW.profile_id IS DISTINCT FROM OLD.profile_id
       OR NEW.pack_id IS DISTINCT FROM OLD.pack_id
       OR NEW.granted_at IS DISTINCT FROM OLD.granted_at THEN
        RAISE EXCEPTION 'device pack grant identity is immutable'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER device_pack_grant_no_reactivation
    BEFORE UPDATE ON device_pack_grants
    FOR EACH ROW EXECUTE FUNCTION prevent_device_pack_grant_reactivation();

-- Trusted internal issuance.  A grant may only target an active profile on an
-- active binding/ready device and an existing story pack.
CREATE FUNCTION grant_device_pack_grant(
    p_id text,
    p_profile_id text,
    p_pack_id text,
    p_granted_at timestamptz DEFAULT NULL
) RETURNS text
LANGUAGE plpgsql AS $$
DECLARE
    effective_granted_at timestamptz := COALESCE(p_granted_at, now());
BEGIN
    IF p_id IS NULL OR p_id = ''
       OR p_profile_id IS NULL OR p_profile_id = ''
       OR p_pack_id IS NULL OR p_pack_id = '' THEN
        RAISE EXCEPTION 'device pack grant requires id, profile and pack'
            USING ERRCODE = '23514';
    END IF;

    PERFORM 1
      FROM device_profiles p
      JOIN device_bindings b
        ON b.id = p.binding_id
       AND b.family_id = p.family_id
      JOIN devices d
        ON d.id = b.device_id
     WHERE p.id = p_profile_id
       AND p.ended_at IS NULL
       AND b.ended_at IS NULL
       AND d.state = 'ready'
     FOR SHARE OF p, b, d;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'device profile unavailable'
            USING ERRCODE = '23514';
    END IF;

    PERFORM 1
      FROM story_packs
     WHERE id = p_pack_id
     FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'story pack unavailable'
            USING ERRCODE = '23503';
    END IF;

    INSERT INTO device_pack_grants
        (id, profile_id, pack_id, granted_at, revoked_at)
    VALUES
        (p_id, p_profile_id, p_pack_id, effective_granted_at, NULL);
    RETURN p_id;
END $$;

-- Trusted internal revocation.  It deliberately does not require the device
-- or profile to still be active so an old grant can always be retired.
CREATE FUNCTION revoke_device_pack_grant(
    p_id text,
    p_revoked_at timestamptz DEFAULT NULL
) RETURNS boolean
LANGUAGE plpgsql AS $$
DECLARE
    updated integer;
BEGIN
    IF p_id IS NULL OR p_id = '' THEN
        RAISE EXCEPTION 'device pack grant id is required'
            USING ERRCODE = '23514';
    END IF;

    UPDATE device_pack_grants
       SET revoked_at = COALESCE(p_revoked_at, now())
     WHERE id = p_id
       AND revoked_at IS NULL;
    GET DIAGNOSTICS updated = ROW_COUNT;
    RETURN updated = 1;
END $$;

-- Authorization check: default deny unless an unrevoked, already-effective
-- grant exists for this exact profile and pack, and the profile's device,
-- binding and profile are all active and ready.  The grant row is locked FOR
-- SHARE so a concurrent revocation is serialized against the authorizing
-- ingestion transaction.
CREATE FUNCTION device_pack_grant_allows(
    p_device_id text,
    p_profile_id text,
    p_pack_id text
) RETURNS boolean
LANGUAGE plpgsql AS $$
BEGIN
    IF p_device_id IS NULL OR p_device_id = ''
       OR p_profile_id IS NULL OR p_profile_id = ''
       OR p_pack_id IS NULL OR p_pack_id = '' THEN
        RETURN false;
    END IF;

    PERFORM 1
      FROM device_pack_grants g
      JOIN device_profiles p
        ON p.id = g.profile_id
      JOIN device_bindings b
        ON b.id = p.binding_id
       AND b.family_id = p.family_id
      JOIN devices d
        ON d.id = b.device_id
      JOIN story_packs sp
        ON sp.id = g.pack_id
     WHERE g.profile_id = p_profile_id
       AND g.pack_id = p_pack_id
       AND sp.id = p_pack_id
       AND p.ended_at IS NULL
       AND b.ended_at IS NULL
       AND d.id = p_device_id
       AND d.state = 'ready'
       AND g.revoked_at IS NULL
       AND g.granted_at <= now()
     LIMIT 1
     FOR SHARE OF g, p, b, d;
    RETURN FOUND;
END $$;

COMMIT;
