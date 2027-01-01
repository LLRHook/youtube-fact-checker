"""Shared fixtures for the YouTube Fact Checker test suite."""

import os
import tempfile
import asyncio
from contextlib import asynccontextmanager

import pytest
import pytest_asyncio

# Set dummy env vars before any backend imports so config.Settings reads them
os.environ.setdefault("ANTHROPIC_API_KEY", "test-key")
os.environ.setdefault("BRAVE_API_KEY", "test-key")

from backend import database as db  # noqa: E402


@pytest.fixture()
def tmp_db(monkeypatch, tmp_path):
    """Use SQLite by default; run the same contracts on an isolated PG schema."""
    db_path = str(tmp_path / "test.db")
    monkeypatch.setattr(db, "_DB_PATH", db_path)
    url = os.getenv("TEST_DATABASE_URL", "")
    if not url:
        monkeypatch.setattr(db, "_DATABASE_URL", "")
        yield db_path
        return
    import uuid
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
    schema = "test_" + uuid.uuid4().hex
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        monkeypatch.setattr(db, "_DATABASE_URL", make_conninfo(
            url, options="-csearch_path=" + schema,
        ))
        try:
            yield db_path
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


@pytest_asyncio.fixture()
async def init_test_db(tmp_db):
    """Initialise the temporary database schema."""
    await db.init_db()
    return tmp_db


@pytest_asyncio.fixture()
async def client(init_test_db):
    """Async HTTP test client against the FastAPI app (no background tasks)."""
    import httpx
    from backend.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac


@pytest_asyncio.fixture()
async def seed_video(init_test_db):
    """Insert a completed video with claims and sources into the temp DB."""
    video_id = "dQw4w9WgXcQ"
    await db.create_video(video_id, "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    await db.update_video_results(
        video_id,
        title="Test Video",
        channel="TestChannel",
        duration_seconds=120.0,
        transcript_text="This is a test transcript.",
        overall_truth_percentage=75,
        summary="Test summary with 2 claims.",
        processing_time_seconds=5.0,
    )
    claims = [
        {
            "text": "The Earth orbits the Sun.",
            "timestamp_seconds": 10,
            "truth_percentage": 95,
            "confidence": 0.9,
            "reasoning": "Well-established scientific fact.",
            "category": "fact",
            "sources": [
                {"title": "NASA", "url": "https://nasa.gov", "snippet": "Earth orbits Sun."},
            ],
        },
        {
            "text": "Water boils at 100C at sea level.",
            "timestamp_seconds": 30,
            "truth_percentage": 90,
            "confidence": 0.85,
            "reasoning": "Standard chemistry.",
            "category": "fact",
            "sources": [],
        },
    ]
    await db.create_claims(video_id, claims)
    return video_id


@pytest.fixture()
def capture_db_queries(monkeypatch):
    """Wrap db._db() to record executed SQL queries and fetched row counts on SQLite or Postgres."""

    class QueryRecorder:
        def __init__(self):
            self.queries: list[str] = []
            self.rows_fetched: int = 0

        def reset(self):
            self.queries.clear()
            self.rows_fetched = 0

    recorder = QueryRecorder()
    orig_db = db._db

    class _RecordingCursor:
        def __init__(self, inner):
            self._inner = inner

        @property
        def lastrowid(self):
            return self._inner.lastrowid

        async def fetchone(self):
            row = await self._inner.fetchone()
            if row is not None:
                recorder.rows_fetched += 1
            return row

        async def fetchall(self):
            rows = await self._inner.fetchall()
            recorder.rows_fetched += len(rows)
            return rows

    class _RecordingQuery:
        def __init__(self, conn, query, params):
            self._conn = conn
            self._query = query
            self._params = params
            self._ctx = None

        async def __aenter__(self):
            recorder.queries.append(" ".join(self._query.split()))
            self._ctx = self._conn.execute(self._query, self._params)
            cursor = await self._ctx.__aenter__()
            return _RecordingCursor(cursor)

        async def __aexit__(self, exc_type, exc, tb):
            return await self._ctx.__aexit__(exc_type, exc, tb)

        def __await__(self):
            recorder.queries.append(" ".join(self._query.split()))
            return self._conn.execute(self._query, self._params).__await__()

    class _RecordingConnection:
        def __init__(self, inner):
            self._inner = inner

        def execute(self, query, parameters=()):
            return _RecordingQuery(self._inner, query, parameters)

        async def executescript(self, script):
            return await self._inner.executescript(script)

        async def commit(self):
            return await self._inner.commit()

        async def rollback(self):
            return await self._inner.rollback()

    @asynccontextmanager
    async def wrapped_db():
        async with orig_db() as conn:
            yield _RecordingConnection(conn)

    monkeypatch.setattr(db, "_db", wrapped_db)
    return recorder
