"""Prepare the database automatically on Vercel.

Runs once per cold start (from foodyx/wsgi.py, only when VERCEL is set) and
again from the setup page if tables are still missing:

1. If the repository has no migration files, generate them in /tmp.
2. Take a database lock so only one Vercel instance creates tables at a time.
3. Apply migrations. If an earlier, interrupted attempt left a half-built
   database that holds no FoodyX data yet, clear it and build it again.
   Then add any columns/tables that newer versions of the code introduced.
4. On a completely empty database, load the demo data (plans, super admin,
   demo restaurant) unless FOODYX_SEED_DEMO=0.

Failures are logged (Vercel → Logs) and remembered in LAST_ERROR so the
setup page can show the reason. They never stop the site from starting.
"""
import importlib
import logging
import os
import traceback

logger = logging.getLogger("foodyx.boot")

LAST_ERROR = ""
LOCK_ID = 7_301_955  # arbitrary number shared by all FoodyX instances


def _remember(step, exc):
    global LAST_ERROR
    text = str(exc).strip()
    LAST_ERROR = f"{step}: {exc.__class__.__name__}: {text.splitlines()[0][:300] if text else ''}"
    logger.error("Automatic %s failed\n%s", step, traceback.format_exc())


def _alias_and_lock():
    """Connection to migrate with, and whether a session lock works on it."""
    from django.conf import settings

    alias = "direct" if "direct" in settings.DATABASES else "default"
    host = str(settings.DATABASES[alias].get("HOST", ""))
    return alias, "-pooler" not in host  # PgBouncer (transaction mode) can't hold session locks


def _wipe_if_unused(connection):
    """Drop leftover tables, but only when no FoodyX data can exist yet."""
    tables = connection.introspection.table_names()
    if "core_user" in tables:
        return False
    with connection.cursor() as cur:
        for name in tables:
            cur.execute(f'DROP TABLE IF EXISTS "{name}" CASCADE')
    logger.warning("Cleared %d leftover tables from an interrupted setup", len(tables))
    return True


def _migrate(alias):
    from django.core.management import call_command
    from django.db import connections
    from django.db.utils import ProgrammingError

    try:
        call_command("migrate", database=alias, interactive=False, verbosity=0)
    except ProgrammingError as exc:
        if "already exists" not in str(exc):
            raise
        # Half-built database from an interrupted attempt.
        # Keep the same connection open: it holds the setup lock.
        conn = connections[alias]
        if _wipe_if_unused(conn):
            call_command("migrate", database=alias, interactive=False, verbosity=0)
        else:
            call_command("migrate", database=alias, interactive=False, verbosity=0, fake_initial=True)


def _sync_schema(alias):
    """Add tables and columns that newer code needs to an existing database.

    Migrations are generated fresh in /tmp on each cold start, so they always
    look like a single "initial" migration that the database has already
    applied. New fields added in later versions would never reach the
    database that way. This step compares the models with the real tables and
    adds anything missing. It only ever adds; it never drops or alters.
    """
    from django.apps import apps
    from django.conf import settings
    from django.db import connections

    conn = connections[alias]
    temp_apps = set(getattr(settings, "FX_TEMP_MIGRATIONS", []))
    if not temp_apps:
        return
    tables = set(conn.introspection.table_names())
    added = []
    with conn.schema_editor() as editor:
        for model in apps.get_models():
            meta = model._meta
            if meta.app_label not in temp_apps or not meta.managed or meta.proxy:
                continue
            if meta.db_table not in tables:
                editor.create_model(model)
                added.append(meta.db_table)
                continue
            with conn.cursor() as cur:
                columns = {c.name for c in conn.introspection.get_table_description(cur, meta.db_table)}
            for field in meta.local_fields:
                if field.column and field.column not in columns:
                    editor.add_field(model, field)
                    added.append(f"{meta.db_table}.{field.column}")
    if added:
        logger.warning("Added to the database schema: %s", ", ".join(added))


STATE_TABLE = "fx_schema_state"


def schema_fingerprint():
    """A short hash of every table and column the code expects."""
    import hashlib

    from django.apps import apps
    from django.db import connection

    parts = []
    for model in sorted(apps.get_models(), key=lambda m: m._meta.db_table):
        meta = model._meta
        if not meta.managed or meta.proxy:
            continue
        cols = sorted(f"{f.column}:{f.db_type(connection)}:{f.null}" for f in meta.local_fields if f.column)
        parts.append(meta.db_table + "(" + ",".join(cols) + ")")
        for f in meta.local_many_to_many:
            parts.append(f"m2m:{f.m2m_db_table()}")
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:32]


def _stored_fingerprint():
    from django.db import connection

    try:
        with connection.cursor() as cur:
            cur.execute(f"SELECT fingerprint FROM {STATE_TABLE} WHERE id = 1")
            row = cur.fetchone()
        return row[0] if row else None
    except Exception:
        # Table not there yet (first start) or the database is unreachable:
        # take the slow, careful path.
        try:
            connection.close()
        except Exception:
            pass
        return None


def _store_fingerprint(alias, fingerprint):
    from django.db import connections

    try:
        with connections[alias].cursor() as cur:
            cur.execute(f"CREATE TABLE IF NOT EXISTS {STATE_TABLE} (id integer PRIMARY KEY, fingerprint varchar(64) NOT NULL)")
            cur.execute(f"DELETE FROM {STATE_TABLE} WHERE id = 1")
            cur.execute(f"INSERT INTO {STATE_TABLE} (id, fingerprint) VALUES (1, %s)", [fingerprint])
    except Exception as exc:  # not fatal: the next start just takes the slow path
        logger.warning("Could not record the schema version: %s", exc)


def prepare_database():
    """Returns True when the tables are in place."""
    global LAST_ERROR
    from django.conf import settings
    from django.core.management import call_command
    from django.db import connections

    if not getattr(settings, "DATABASE_URL", None):
        logger.warning("No Postgres connection string found; skipping database preparation.")
        return False

    # Fast path: if the database already matches this version of the code,
    # skip migrations entirely. One small query instead of 10-20 seconds of
    # makemigrations + migrate + schema checks on every cold start.
    fingerprint = schema_fingerprint()
    if _stored_fingerprint() == fingerprint:
        LAST_ERROR = ""
        return True

    temp_apps = getattr(settings, "FX_TEMP_MIGRATIONS", [])
    try:
        if temp_apps:
            logger.info("Generating migrations in /tmp for %s", ", ".join(temp_apps))
            call_command("makemigrations", *temp_apps, interactive=False, verbosity=0)
            # The files were written a moment ago; make Python's import system
            # look at the folders again instead of using its cached listing.
            importlib.invalidate_caches()
    except Exception as exc:
        _remember("makemigrations", exc)
        return False

    alias, can_lock = _alias_and_lock()
    conn = connections[alias]
    try:
        if can_lock:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_advisory_lock(%s)", [LOCK_ID])
        try:
            _migrate(alias)
            _sync_schema(alias)
            LAST_ERROR = ""
            _seed_if_empty()
            _store_fingerprint(alias, fingerprint)
        finally:
            if can_lock:
                try:
                    with conn.cursor() as cur:
                        cur.execute("SELECT pg_advisory_unlock(%s)", [LOCK_ID])
                except Exception:
                    pass
            conn.close()
    except Exception as exc:
        _remember("migrate", exc)
        return False

    return True


def _seed_if_empty():
    """Load demo data into an empty database (runs while holding the lock)."""
    from django.core.management import call_command

    if os.environ.get("FOODYX_SEED_DEMO", "1") != "1":
        return
    try:
        from django.contrib.auth import get_user_model

        if not get_user_model().objects.exists():
            logger.info("Empty database: loading demo data")
            # A short history keeps the first start well inside Vercel's time limit.
            call_command("seed_demo", days=2)
    except Exception as exc:
        _remember("demo data", exc)
