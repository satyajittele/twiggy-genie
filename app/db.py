"""Database access: one connection pool, two helpers, and the first-start setup.

SQL uses numbered parameters ($1, $2), so values never become part of the SQL text.
"""
import json
import re
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

import asyncpg

from . import config
from .guardrails import looks_injected
from .config import ROOT
from .local_db import LocalDatabase

_pool: asyncpg.Pool | None = None
_local: LocalDatabase | None = None


async def fetch(sql: str, *params) -> list[asyncpg.Record]:
    return await _pool.fetch(sql, *params)


@asynccontextmanager
async def transaction():
    """`async with transaction() as tx:` commits at the end, or rolls back if anything is raised."""
    async with _pool.acquire() as connection:
        async with connection.transaction():
            yield connection


def _clean_url(url: str) -> str:
    """Makes a pasted connection string safe to use.

    A password may contain # / ? or @, which would cut the address short, so it is percent-encoded
    (existing %40 style codes are kept). Some hosts add channel_binding, which asyncpg does not know.
    """
    login = re.fullmatch(r"(\w+://[^:/@]+:)(.*)(@[^@]+)", url.strip())
    if login:
        url = login[1] + quote(login[2], safe="%") + login[3]
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k != "channel_binding"]
    return urlunsplit(parts._replace(query=urlencode(query)))


async def _prepare_connection(connection):
    await connection.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


async def _keep_as_is(connection):
    """asyncpg normally sends a clean-up query after every use of a connection. This app never changes
    session settings, so there is nothing to clean up, and each query saves a trip to the database.
    An open transaction is still rolled back by asyncpg itself."""


async def init_db():
    """Opens the pool, creates missing tables, and loads the dataset once."""
    global _pool, _local
    url = _clean_url(config.database_url())
    if not url:
        _local = LocalDatabase(config.LOCAL_DB_DIR)
        url = _local.url
    _pool = await asyncpg.create_pool(
        url,
        min_size=0,
        # PGlite is a single session, so transactions must not overlap. Supabase's free pooler allows
        # about 15 connections, and during a deploy the old and the new server run at the same time.
        max_size=1 if _local else 5,
        # Remembering prepared statements saves another trip. PGlite and Supabase's transaction pooler
        # (port 6543) cannot do that.
        statement_cache_size=0 if _local or urlsplit(url).port == 6543 else 100,
        reset=_keep_as_is,
        max_inactive_connection_lifetime=60,
        init=_prepare_connection,
    )
    schema = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
    for statement in re.sub(r"--.*", "", schema).split(";"):
        if statement.strip():
            await _pool.execute(statement)
    await _seed()


async def close_db():
    global _pool, _local
    if _local:
        _pool.terminate()  # PGlite never answers a polite goodbye, and close() would wait for it
        _local.stop()
    elif _pool:
        await _pool.close()
    _pool = _local = None


def read_dataset(name: str) -> list[dict]:
    return json.loads((ROOT / "data" / f"{name}.json").read_text(encoding="utf-8"))


async def _seed():
    """Loads the dataset if the tables are empty. Ids are kept exactly as given."""
    if (await fetch("SELECT count(*) AS n FROM dishes"))[0]["n"] > 0:
        return
    restaurants = [
        {**r, "raw_description": r["description"], "content_flagged": looks_injected(r["description"])}
        for r in read_dataset("restaurants")
    ]
    dishes = read_dataset("dishes")
    async with transaction() as tx:
        await tx.execute(
            """INSERT INTO restaurants (id, name, city, cuisine, raw_description, content_flagged,
                                        lat, lng, rating, open_hours, is_open, price_band)
               SELECT id, name, city, cuisine, raw_description, content_flagged,
                      lat, lng, rating, open_hours, is_open, price_band
               FROM jsonb_to_recordset($1::jsonb) AS r (id text, name text, city text, cuisine text,
                 raw_description text, content_flagged boolean, lat float8, lng float8, rating float8,
                 open_hours text, is_open boolean, price_band int)
               ON CONFLICT (id) DO NOTHING""",
            restaurants,
        )
        await tx.execute(
            """INSERT INTO dishes (id, restaurant_id, name, veg_type, jain_friendly, spice_level,
                                   allergens, price, prep_minutes, rating)
               SELECT id, restaurant_id, name, veg_type, jain_friendly, spice_level,
                      ARRAY(SELECT jsonb_array_elements_text(allergens)), price, prep_minutes, rating
               FROM jsonb_to_recordset($1::jsonb) AS d (id text, restaurant_id text, name text,
                 veg_type text, jain_friendly boolean, spice_level int, allergens jsonb, price int,
                 prep_minutes int, rating float8)
               ON CONFLICT (id) DO NOTHING""",
            dishes,
        )
    print(f"Loaded {len(restaurants)} restaurants and {len(dishes)} dishes")
