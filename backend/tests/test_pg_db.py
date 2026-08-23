"""
Tests for the Postgres document adapter (backend/pg_db.py).

The pure logic (URL normalization, document matching, cloning) is tested
directly. A full DB round-trip is only run when TEST_DATABASE_URL is set,
so CI without a Postgres instance skips it cleanly.
"""

import os
import sys

import pytest

os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("DATABASE_URL", "")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from pg_db import PostgresDatabase  # noqa: E402


def test_normalize_rewrites_scheme_to_psycopg():
    out = PostgresDatabase._normalize_database_url("postgres://user:pw@host:5432/db")
    assert out.startswith("postgresql+psycopg://")
    out2 = PostgresDatabase._normalize_database_url("postgresql://user:pw@host/db")
    assert out2.startswith("postgresql+psycopg://")


def test_normalize_strips_pgbouncer_param():
    out = PostgresDatabase._normalize_database_url(
        "postgresql://user:pw@host:5432/db?pgbouncer=true&sslmode=require"
    )
    assert "pgbouncer" not in out
    assert "sslmode=require" in out


def test_normalize_empty_is_noop():
    assert PostgresDatabase._normalize_database_url("") == ""


def test_matches_equality_semantics():
    doc = {"user_id": "u1", "role": "admin"}
    assert PostgresDatabase._matches(doc, {"user_id": "u1"}) is True
    assert PostgresDatabase._matches(doc, {"user_id": "u1", "role": "admin"}) is True
    assert PostgresDatabase._matches(doc, {"user_id": "u2"}) is False
    # empty / None query matches everything
    assert PostgresDatabase._matches(doc, {}) is True
    assert PostgresDatabase._matches(doc, None) is True


def test_clone_is_deep():
    doc = {"items": [{"qty": 1}]}
    clone = PostgresDatabase._clone(doc)
    clone["items"][0]["qty"] = 99
    assert doc["items"][0]["qty"] == 1


# --------------------------------------------------------------- query pushdown
def _compile(stmt):
    from sqlalchemy.dialects import postgresql

    return str(
        stmt.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )


def test_split_query_partitions_by_type():
    sql_filters, residual = PostgresDatabase._split_query(
        {"email": "a@b.com", "active": True, "qty": 3}
    )
    assert sql_filters == {"email": "a@b.com"}
    assert residual == {"active": True, "qty": 3}


def test_string_filter_is_pushed_into_sql():
    stmt, residual = PostgresDatabase._build_select("users", {"email": "a@b.com"})
    sql = _compile(stmt)
    # The equality is expressed against the JSONB text accessor in SQL,
    # i.e. the DB filters — not a Python-side scan of every row.
    assert "->> 'email'" in sql
    assert "'a@b.com'" in sql
    assert "collection_name" in sql
    assert residual == {}


def test_nonstring_filter_stays_residual():
    stmt, residual = PostgresDatabase._build_select(
        "carts", {"user_id": "u1", "active": True}
    )
    sql = _compile(stmt)
    assert "->> 'user_id'" in sql
    # Boolean value must not be pushed to SQL; it is applied in Python.
    assert "active" not in sql
    assert residual == {"active": True}


def test_empty_query_selects_collection_only():
    stmt, residual = PostgresDatabase._build_select("products", None)
    sql = _compile(stmt)
    assert "->>" not in sql
    assert residual == {}


# --------------------------------------------------------------- optional round-trip
TEST_DB_URL = os.getenv("TEST_DATABASE_URL", "")


@pytest.mark.skipif(not TEST_DB_URL, reason="TEST_DATABASE_URL not set")
def test_document_roundtrip_against_real_postgres():
    db = PostgresDatabase(TEST_DB_URL)
    assert db.SessionLocal is not None, f"init failed: {db.init_error}"

    collection = "pytest_docs"
    db.delete_many(collection, {})

    db.insert_one(collection, {"user_id": "u1", "n": 1})
    db.insert_one(collection, {"user_id": "u2", "n": 2})
    assert len(db.find(collection, {})) == 2
    assert db.find_one(collection, {"user_id": "u1"})["n"] == 1

    db.update_one(collection, {"user_id": "u1"}, {"$set": {"n": 42}})
    assert db.find_one(collection, {"user_id": "u1"})["n"] == 42

    assert db.delete_many(collection, {"user_id": "u1"}) == 1
    assert len(db.find(collection, {})) == 1
    db.delete_many(collection, {})
