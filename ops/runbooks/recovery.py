"""Create a consistent Beside backup and rehearse a quarantined restore."""
import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

ROOT = Path(__file__).resolve().parents[2]
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
ENDED = ("family_members", "device_bindings", "device_profiles", "teaching")


def outside_repository(value):
    if not value:
        raise ValueError("path required")
    path = Path(value).expanduser().resolve()
    if path == ROOT or ROOT in path.parents:
        raise ValueError("backup paths must be outside repository")
    return path


def file_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def pg_environment(url):
    # Pass libpq parameters through environment variables, never command arguments.
    params = conninfo_to_dict(url)
    defaults = psycopg.pq.Conninfo.get_defaults()
    mapping = {x.keyword.decode(): x.envvar.decode() for x in defaults if x.envvar}
    if any(key not in mapping for key in params):
        raise ValueError("unsupported connection parameter")
    env = os.environ.copy()
    for variable in mapping.values():
        env.pop(variable, None)
    for key, value in params.items():
        env[mapping[key]] = value
    env["PGCONNECT_TIMEOUT"] = "5"
    return env


def inventory(conn):
    """Inventory immutable published versions and submitted content-addressed assets."""
    versions, assets = [], {}
    for pack, revision, raw, digest in conn.execute("""SELECT p.pack_id,s.revision,p.manifest_bytes,p.manifest_sha256
            FROM story_pack_publications p JOIN story_packs s ON s.id=p.pack_id ORDER BY p.pack_id"""):
        raw = bytes(raw)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("publication integrity failure")
        versions.append([pack, revision, digest])
        _assets(json.loads(raw), assets)
    for table in ("story_public_applications", "story_class_applications"):
        for raw, digest in conn.execute(sql.SQL("SELECT manifest_bytes,manifest_sha256 FROM {}").format(sql.Identifier(table))):
            raw = bytes(raw)
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("application integrity failure")
            _assets(json.loads(raw), assets)
    migrations = [list(row) for row in conn.execute("SELECT version,filename,sha256 FROM schema_migrations ORDER BY version")]
    identity = conn.execute("SELECT database_id FROM beside_database_identity WHERE singleton").fetchone()
    if not identity:
        raise ValueError("database identity missing")
    return {"databaseId": str(identity[0]), "versions": versions, "assets": assets, "migrations": migrations}


def _assets(manifest, assets):
    for asset in manifest["assets"]:
        digest, size = asset["sha256"], asset["size"]
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest) or type(size) is not int or size < 0:
            raise ValueError("invalid asset metadata")
        if digest in assets and assets[digest] != size:
            raise ValueError("inconsistent asset size")
        assets[digest] = size


def copy_assets(source, target, assets):
    target.mkdir()
    for digest, size in assets.items():
        if not DIGEST.fullmatch(digest):
            raise ValueError("invalid digest")
        path = source / digest
        if path.is_symlink() or not path.is_file() or path.stat().st_size != size or file_hash(path) != digest:
            raise ValueError("missing or damaged asset")
        dest = target / digest
        shutil.copyfile(path, dest)
        if dest.stat().st_size != size or file_hash(dest) != digest:
            raise ValueError("asset copy integrity failure")


def backup(url, store, destination, dump_tool):
    if destination.exists() or destination == store or store in destination.parents:
        raise ValueError("destination must be new and outside asset store")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        stage = Path(temporary) / "backup"
        stage.mkdir()
        with psycopg.connect(url, autocommit=True) as conn, conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            snapshot = conn.execute("SELECT pg_export_snapshot()").fetchone()[0]
            contents = inventory(conn)
            with (stage / "database.dump").open("wb") as output:
                result = subprocess.run([dump_tool, "--format=custom", "--no-owner", "--no-privileges",
                    "--snapshot=" + snapshot], env=pg_environment(url), stdout=output, stderr=subprocess.DEVNULL)
            if result.returncode:
                raise ValueError("database dump failed")
            copy_assets(store, stage / "assets", contents["assets"])
        manifest = {"format": 1, "databaseSha256": file_hash(stage / "database.dump"), "inventory": contents}
        (stage / "manifest.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf8")
        stage.rename(destination)


def verify_backup(directory):
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf8"))
    if manifest.get("format") != 1 or file_hash(directory / "database.dump") != manifest["databaseSha256"]:
        raise ValueError("database archive integrity failure")
    for digest, size in manifest["inventory"]["assets"].items():
        if not DIGEST.fullmatch(digest) or type(size) is not int or size < 0:
            raise ValueError("invalid asset inventory")
        path = directory / "assets" / digest
        if path.is_symlink() or not path.is_file() or path.stat().st_size != size or file_hash(path) != digest:
            raise ValueError("backup asset integrity failure")
    return manifest


def _active_authorizations(conn):
    # Compare every revocation-bearing table, plus relationship and cancellation states.
    fields = list(conn.execute("""SELECT table_name,column_name FROM information_schema.columns
        WHERE table_schema='public' AND column_name IN ('revoked_at','retired_at','disabled_at','ended_at','cancelled_at','withdrawn_at')"""))
    result = {}
    for table, column in fields:
        if column == "ended_at" and table not in ENDED:
            continue
        if column == "cancelled_at" and table not in ("tasks", "family_plans"):
            continue
        keys = [r[0] for r in conn.execute("""SELECT kcu.column_name FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu ON tc.constraint_name=kcu.constraint_name
             AND tc.table_schema=kcu.table_schema AND tc.table_name=kcu.table_name
            WHERE tc.table_schema='public' AND tc.table_name=%s AND tc.constraint_type='PRIMARY KEY'
            ORDER BY kcu.ordinal_position""", (table,))]
        if not keys:
            raise ValueError("authorization table has no primary key")
        query = sql.SQL("SELECT {} FROM {} WHERE {} IS NULL").format(
            sql.SQL(",").join(map(sql.Identifier, keys)), sql.Identifier(table), sql.Identifier(column))
        result[(table, column)] = set(conn.execute(query).fetchall())
    # Permissions can also be removed by changing a role, status or enabled flag.
    checks = {
        "child_access": "SELECT member_id,child_id,family_id,role FROM child_access",
        "family_admin": "SELECT id,is_admin FROM family_members WHERE ended_at IS NULL",
        "teaching_role": "SELECT id,class_id,role FROM teaching WHERE ended_at IS NULL",
        "enrollment": "SELECT id,child_id,class_id FROM enrollments WHERE status='active'",
        "ready_device": "SELECT id FROM devices WHERE state='ready'",
        "content_reviewer": "SELECT account_id FROM story_content_reviewers WHERE enabled",
        "class_reviewer": "SELECT class_id,account_id FROM story_class_reviewers WHERE enabled",
    }
    for name, query in checks.items():
        result[(name, "scope")] = set(conn.execute(query).fetchall())
    return result


def _target_identity(conn):
    return conn.execute("SELECT current_database(),host(inet_server_addr()),inet_server_port()").fetchone()


def _require_empty_target(conn):
    name = _target_identity(conn)[0]
    if not re.fullmatch(r"beside_restore_[a-z0-9_]+", name):
        raise ValueError("target must be a dedicated restore database")
    count = conn.execute("""SELECT (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public') + (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='public') + (SELECT count(*) FROM pg_namespace WHERE nspname NOT IN ('public','information_schema')
        AND nspname NOT LIKE 'pg_%')""").fetchone()[0]
    if count:
        raise ValueError("target database is not empty")


def restore_drill(source_url, target_url, directory, asset_destination, restore_tool):
    settings = conninfo_to_dict(target_url)
    if (os.environ.get("PGHOSTADDR") or os.environ.get("PGSERVICE")
            or settings.get("host") not in ("localhost", "127.0.0.1", "::1") or settings.get("service")
            or settings.get("hostaddr", "127.0.0.1") not in ("127.0.0.1", "::1")):
        raise ValueError("restore target must be local")
    if asset_destination.exists():
        raise ValueError("asset destination must be new")
    manifest = verify_backup(directory)
    asset_destination.parent.mkdir(parents=True, exist_ok=True)
    with psycopg.connect(source_url, autocommit=True) as source, psycopg.connect(target_url, autocommit=True) as target:
        source_id, target_id = _target_identity(source), _target_identity(target)
        if not target_id[1] or not ipaddress.ip_address(target_id[1]).is_loopback or source_id[0] == target_id[0]:
            raise ValueError("source and target must differ")
        _require_empty_target(target)
        # The source must remain available for comparison. The restored database is never activated.
        with source.transaction():
            source.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            identity = source.execute("SELECT database_id FROM beside_database_identity WHERE singleton").fetchone()
            if not identity or str(identity[0]) != manifest["inventory"]["databaseId"]:
                raise ValueError("source database does not match backup lineage")
            current = _active_authorizations(source)
        with tempfile.TemporaryDirectory(dir=asset_destination.parent) as temporary:
            staged_assets = Path(temporary) / "assets"
            copy_assets(directory / "assets", staged_assets, manifest["inventory"]["assets"])
            with (directory / "database.dump").open("rb") as archive:
                result = subprocess.run([restore_tool, "--single-transaction", "--exit-on-error", "--no-owner",
                    "--no-privileges", "--dbname=" + target_id[0]], env=pg_environment(target_url), stdin=archive,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if result.returncode:
                raise ValueError("database restore failed; keep target isolated")
            try:
                restored = _active_authorizations(target)
            finally:
                # Commit quarantine independently of subsequent verification failures.
                quarantine(target)
            if inventory(target) != manifest["inventory"]:
                raise ValueError("restored resource versions differ; target remains quarantined")
            differences = {table + "." + column: len(ids - current.get((table, column), set()))
                           for (table, column), ids in restored.items() if ids - current.get((table, column), set())}
            staged_assets.rename(asset_destination)
    return {"quarantined": True, "publishedVersions": len(manifest["inventory"]["versions"]),
            "assets": len(manifest["inventory"]["assets"]), "staleAuthorizations": differences}


def quarantine(target):
    """Invalidate restored identities before any further verification or activation."""
    with target.transaction():
        target.execute("UPDATE accounts SET disabled_at=now() WHERE disabled_at IS NULL")
        target.execute("UPDATE account_password_credentials SET retired_at=GREATEST(now(),created_at) WHERE retired_at IS NULL")
        target.execute("UPDATE app_sessions SET revoked_at=GREATEST(now(),issued_at) WHERE revoked_at IS NULL")
        target.execute("UPDATE device_credentials SET revoked_at=now() WHERE revoked_at IS NULL")
        target.execute("UPDATE device_factory_credentials SET revoked_at=GREATEST(now(),issued_at) WHERE revoked_at IS NULL")
        target.execute("UPDATE devices SET state='lost'")
        remaining = target.execute("""SELECT (SELECT count(*) FROM accounts WHERE disabled_at IS NULL)
            + (SELECT count(*) FROM account_password_credentials WHERE retired_at IS NULL)
            + (SELECT count(*) FROM app_sessions WHERE revoked_at IS NULL)
            + (SELECT count(*) FROM device_credentials WHERE revoked_at IS NULL)
            + (SELECT count(*) FROM device_factory_credentials WHERE revoked_at IS NULL)""").fetchone()[0]
        if remaining:
            raise ValueError("quarantine failed; keep target isolated")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("backup")
    b.add_argument("--directory", required=True)
    r = sub.add_parser("restore-drill")
    r.add_argument("--directory", required=True)
    r.add_argument("--assets", required=True)
    r.add_argument("--confirm-isolated", action="store_true", required=True)
    args = parser.parse_args()
    try:
        url = os.environ["DATABASE_URL"]
        directory = outside_repository(args.directory)
        if args.command == "backup":
            backup(url, outside_repository(os.environ["BESIDE_ASSET_STORE"]), directory,
                   os.environ.get("BESIDE_PG_DUMP", "pg_dump"))
            result = {"backup": "complete"}
        else:
            result = restore_drill(url, os.environ["BESIDE_RESTORE_DATABASE_URL"], directory,
                outside_repository(args.assets), os.environ.get("BESIDE_PG_RESTORE", "pg_restore"))
        print(json.dumps(result, sort_keys=True))
        return 0
    except (KeyError, ValueError, OSError, psycopg.Error, subprocess.SubprocessError):
        print("Recovery operation failed. Check isolated target, tools and backup integrity; details redacted.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
