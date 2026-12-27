# -*- coding: utf-8 -*-
"""The store's schema in a database, and a product's own database (docs/design/STORE.md 2.3 and 6.1).

`migrate()` applies the missing migrations of `store_schema.MIGRATIONS`, each one transaction under an advisory lock, after
`SET ROLE factory_owner`: this module alone holds that text. Only `ccbridge store migrate` runs it (and `store start` on a database
that is still empty), never a normal command on the fly. `make_product()` runs as `dbadmin`, who is no superuser."""
import base64
import contextlib
import hashlib
import hmac
import re
import secrets
import time

from . import __version__, orch_base, store, store_schema, store_schema_door

LOCK = 0x63636264               # the advisory lock of migrations
PATIENCE, PAUSE = 10.0, 0.2     # s a migration tries to have its tables; s between two tries
QUIET = {5: "SHARE ROW EXCLUSIVE"}                              # a migration that changes no table lets readers on; any other: nobody
RESTORE_POINT = "SELECT pg_create_restore_point('before_migration_v%d')"      # as the superuser, before a migration
IMPORT_POINT = "SELECT pg_create_restore_point('before_store_import')"
NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,40}")
RESERVED = ("postgres", "template0", "template1", "factory_owner", "all", "none", "public", "replication", "sameuser", "samerole",
            "samegroup", "user", store_schema_door.ROLE) + store_schema.LOGINS


def verifier(password, salt=None, rounds=4096):
    """The SCRAM-SHA-256 verifier PostgreSQL keeps for a password (RFC 5803): made here, so the password itself is in no statement
    and no server log. `password`: ASCII (ours are hex)."""
    salt = salt or secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode("ascii"), salt, rounds)
    stored = hashlib.sha256(hmac.new(salted, b"Client Key", "sha256").digest()).digest()
    server = hmac.new(salted, b"Server Key", "sha256").digest()
    b64 = [base64.b64encode(x).decode("ascii") for x in (salt, stored, server)]
    return f"SCRAM-SHA-256${rounds}:{b64[0]}${b64[1]}:{b64[2]}"


def statements(block):
    """A block's statements, one by one."""
    return [s.strip() for s in block.split(";\n") if s.strip()]


def roles_sql(passwords):
    """The SQL that makes a new server's roles and the database `factory`, for psql as the superuser. {role: password}."""
    return store_schema.ROLES % {r: f"'{verifier(passwords[r])}'" for r in store_schema.LOGINS}


def migrate(before=None):
    """Bring the store to `store_schema.LATEST`. -> (version it had, versions applied). `before(version)` runs first when the
    database already holds a schema (a dump, a restore point); if it raises, nothing was changed."""
    orch_base.refuse_inside_worker()
    c, done = store.open_connection("factory"), []
    try:
        had = store.version_of(c)
        if had > store_schema.LATEST:
            store.check_version(had)                            # raises: newer than this ccbridge
        todo = [m for m in store_schema.MIGRATIONS if m[0] > had]
        if todo and had and before:
            before(had)
        if any(n == 5 for n, _ in todo):
            _door_role(c)
        for n, sql in todo:
            if _apply(c, n, sql):
                done.append(n)
        return had, done
    finally:
        c.close()


def _door_role(c):
    """The role of migration 5, which `factory_owner` cannot make: the server's, so one that another database of it made is there already."""
    def there():
        k = c.cursor()
        k.execute("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = %s) AND pg_has_role('factory', %s, 'SET')", (store_schema_door.ROLE,) * 2)
        yes = k.fetchone()[0]
        c.rollback()
        return yes
    try:
        if there():
            return
    except store.client().Error:                                # `pg_has_role` knows no such role
        c.rollback()
    d = store.open_connection("dbadmin", "postgres")
    try:
        d.autocommit = True
        for sql in store_schema_door.MAKE:
            with contextlib.suppress(store.client().errors.DuplicateObject):
                d.cursor().execute(sql)
    except store.client().Error as e:
        raise store.StoreError(f"the role {store_schema_door.ROLE} could not be made, the store is unchanged: {str(e).strip().splitlines()[0]}") from e
    finally:
        d.close()


class _Busy(Exception):
    """Somebody holds one of the tables."""


def _apply(c, n, sql):
    """One migration, one transaction; False when another `migrate` was faster. It never waits for a table: whoever waits for one stops all that
    come after, so it asks for all of them at once, lets go, and asks again for `PATIENCE` s."""
    end = time.monotonic() + PATIENCE
    while True:
        try:
            return _once(c, n, sql)
        except _Busy:
            if time.monotonic() >= end:
                raise store.StoreError(f"migration {n} was not begun, the store stays at version {n - 1}: for {PATIENCE:.0f} s somebody held one of "
                                       "its tables (a dump, a long job of the store): try again when that is over") from None
        time.sleep(PAUSE)


def _take(k, n):
    """All tables of the store, or none of them: `_Busy`."""
    k.execute("SELECT string_agg(format('%I.%I', schemaname, tablename), ', ' ORDER BY tablename) FROM pg_tables WHERE schemaname = 'public'")
    tables = k.fetchone()[0]
    if tables:
        try:
            k.execute(f"LOCK TABLE {tables} IN {QUIET.get(n, 'ACCESS EXCLUSIVE')} MODE NOWAIT")
        except store.client().errors.LockNotAvailable:
            k.connection.rollback()
            raise _Busy() from None


def _once(c, n, sql):
    pg = store.client()
    try:
        k = c.cursor()
        k.execute("SET LOCAL lock_timeout = '60s'")
        k.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
        k.execute("SET LOCAL ROLE factory_owner")
        k.execute("SELECT to_regclass('public.migrations') IS NOT NULL")
        have = 0
        if k.fetchone()[0]:
            k.execute("SELECT coalesce(max(version), 0) FROM migrations")
            have = k.fetchone()[0]
        if have >= n:
            c.rollback()
            return False
        if have != n - 1:
            raise store.StoreError(f"migration {n} needs version {n - 1}, the store is version {have}")
        _take(k, n)
        k.execute("SET LOCAL lock_timeout = '2s'")
        k.execute(sql)
        k.execute("INSERT INTO migrations (version, ccbridge) VALUES (%s, %s)", (n, __version__))
        c.commit()
        return True
    except pg.Error as e:
        if not c.closed:
            c.rollback()
        first = (str(e).strip().splitlines() or [type(e).__name__])[0]
        raise store.StoreError(f"migration {n} failed, the store stays at version {n - 1}: {first}") from e


def check_product(name):
    """`name` when it can be a product's; StoreError if not."""
    if not NAME_RE.fullmatch(name or "") or name in RESERVED or name.startswith("pg_"):
        raise store.StoreError(f"{name!r} cannot be a product's name: a lower case letter, then letters, digits or _ (at most 41), "
                               "and no name the server uses itself")
    return name


def product_state(name):
    """(its role exists, its database exists)."""
    c = store.open_connection("dbadmin", "postgres")
    try:
        k = c.cursor()
        k.execute("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = %(n)s), EXISTS (SELECT 1 FROM pg_database WHERE datname = %(n)s)",
                  {"n": name})
        return k.fetchone()
    finally:
        c.close()


def make_product(name, password):
    """A product's role and database, both of its name; what a broken run left is finished, not made twice."""
    orch_base.refuse_inside_worker()
    role, database = product_state(check_product(name))
    c = store.open_connection("dbadmin", "postgres")
    try:
        c.autocommit = True                                     # CREATE DATABASE takes no transaction
        for sql in statements(store_schema.PRODUCT.replace("NAME", f'"{name}"')):
            if sql.startswith("CREATE ROLE") and role or sql.startswith("CREATE DATABASE") and database:
                continue
            c.cursor().execute(sql, {"password": verifier(password)})
    except store.client().Error as e:
        raise store.StoreError(f"the product {name} was not finished, run it again: {str(e).strip().splitlines()[0]}") from e
    finally:
        c.close()


def facts():
    """What `store status` shows of a running server, whatever its schema version."""
    c = store.open_connection("factory", wait=1.0)
    try:
        out = {"version": store.version_of(c)}
        k = c.cursor()
        k.execute("SELECT current_setting('server_version'), pg_postmaster_start_time(), current_setting('listen_addresses'), "
                  "pg_database_size(current_database())")
        out["server"], out["since"], out["listen"], out["bytes"] = k.fetchone()
        return out
    finally:
        c.close()
