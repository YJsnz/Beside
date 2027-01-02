-- A logical database lineage identifier survives backups and restores.
BEGIN;
CREATE TABLE beside_database_identity (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    database_id uuid NOT NULL UNIQUE DEFAULT gen_random_uuid()
);
INSERT INTO beside_database_identity(singleton) VALUES (true);
CREATE FUNCTION guard_beside_database_identity() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'database identity is immutable' USING ERRCODE='23514';
END $$;
CREATE TRIGGER beside_database_identity_guard BEFORE UPDATE OR DELETE ON beside_database_identity
    FOR EACH ROW EXECUTE FUNCTION guard_beside_database_identity();
COMMIT;
