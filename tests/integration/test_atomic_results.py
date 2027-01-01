"""The archive and replacement path exercise real SQLite and PostgreSQL."""

import asyncio
import sqlite3

import pytest
import psycopg

from backend import database as db
from backend import main
from backend.config import settings

VIDEO = "ferry000001"
META = dict(
    title="Ferry routes", channel="Maps", duration_seconds=500,
    transcript_text="Fictional routes", overall_truth_percentage=68,
    summary="Updated summary", processing_time_seconds=1.5,
)


def make_claims(count):
    return [
        {
            "text": f"Route {i}", "timestamp_seconds": i,
            "sources": [{"title": f"{i}-{j}", "url": f"https://map.invalid/{i}/{j}"} for j in range(5)],
        }
        for i in range(count)
    ]


@pytest.mark.parametrize("n,statements", [(0,3), (1,5), (30,5), (101,9)])
async def test_publish_one_complete_version(init_test_db, capture_db_queries, n, statements):
    await db.create_video(VIDEO, "https://video.invalid")
    await db.create_claims(VIDEO, make_claims(2))
    capture_db_queries.reset()
    await db.update_video_results(VIDEO, **META, claims_list=make_claims(n))
    if db._DATABASE_URL or sqlite3.sqlite_version_info >= (3, 35, 0):
        assert len(capture_db_queries.queries) == statements
    full = await db.get_claims_for_video(VIDEO)
    assert len(full) == n
    for i, row in enumerate(full):
        assert row["claim_index"] == i+1
        assert [s["title"] for s in row["sources"]] == [f"{i}-{j}" for j in range(5)]
    assert (await db.get_video(VIDEO))["status"] == "completed"
    await db.update_video_results(VIDEO, **META)
    assert await db.get_claims_for_video(VIDEO) == full


async def test_rollback_preserves_previous_sources_and_metadata(init_test_db):
    await db.create_video(VIDEO, "https://video.invalid")
    await db.update_video_results(VIDEO, **META, claims_list=make_claims(1))
    prior = await db.get_video(VIDEO), await db.get_claims_for_video(VIDEO)
    invalid = make_claims(60)
    invalid[-1]["sources"][-1]["url"] = {"not": "a string"}
    with pytest.raises((sqlite3.ProgrammingError, psycopg.ProgrammingError)):
        await db.update_video_results(
            VIDEO, **{**META, "title": "Should roll back"}, claims_list=invalid,
        )
    assert (await db.get_video(VIDEO), await db.get_claims_for_video(VIDEO)) == prior


async def test_competing_publications_are_complete(init_test_db, monkeypatch):
    await db.create_video(VIDEO, "https://video.invalid")
    monkeypatch.setattr(settings, "POSTGRES_POOL_SIZE", 2)
    async with db.storage():
        await asyncio.gather(*(
            db.update_video_results(VIDEO, **{**META, "title": str(n)}, claims_list=make_claims(n))
            for n in (1, 13, 7, 15)
        ))
        latest = int((await db.get_video(VIDEO))["title"])
        detail = await db.get_claims_for_video(VIDEO)
        assert latest == len(detail) and all(len(row["sources"]) == 5 for row in detail)
        if db._DATABASE_URL:
            assert db._pool.get_stats()["connections_num"] <= 2
    assert db._pool is None


@pytest.mark.parametrize("size",[0,2])
async def test_archive_mode_never_starts_checks(client, init_test_db, monkeypatch, size):
    await db.create_video(VIDEO, "https://video.invalid", status="queued")
    for key in ("ANTHROPIC_API_KEY", "BRAVE_API_KEY"):
        monkeypatch.setattr(settings, key, "")
    monkeypatch.setattr(settings, "POSTGRES_POOL_SIZE", size)
    monkeypatch.setattr(settings, "ARCHIVE_ONLY", True)
    monkeypatch.setattr(db, "init_db", lambda: pytest.fail("archive migration"))
    async with main.lifespan(main.app):
        assert main._queue_task is None
        assert (await client.get("/")).headers["location"] == "/videos"
        assert "Read-only archive" in (await client.get("/videos")).text
        assert (await client.get("/api/videos")).json()["items"] == []
        r = await client.post("/api/check", json={"youtube_url": f"https://youtu.be/{VIDEO}"})
        assert r.status_code == 403
        assert (await client.get("/api/check/" + VIDEO)).status_code == 404
        assert (await db.get_video(VIDEO))["status"] == "queued"
        with pytest.raises((sqlite3.OperationalError, psycopg.errors.ReadOnlySqlTransaction)):
            await db.update_video_status(VIDEO, "processing")
    assert db._pool is None


async def test_archive_cannot_create_a_missing_file(tmp_path,monkeypatch):
    missing = tmp_path / "missing.db"
    monkeypatch.setattr(db, "_DATABASE_URL", "")
    monkeypatch.setattr(db, "_DB_PATH", str(missing))
    monkeypatch.setattr(settings, "ARCHIVE_ONLY", True)
    with pytest.raises(sqlite3.OperationalError):
        async with main.lifespan(main.app):
            pytest.fail("unexpected startup")
    assert not missing.exists()
