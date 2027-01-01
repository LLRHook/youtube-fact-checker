"""Persistent video/claim storage: SQLite locally, Postgres when DATABASE_URL is set."""

import logging
import sqlite3

import aiosqlite
from contextlib import asynccontextmanager
from pathlib import Path
from backend.config import settings

logger = logging.getLogger(__name__)

_DB_PATH = settings.DATABASE_PATH
_DATABASE_URL = settings.DATABASE_URL
_pool = None


@asynccontextmanager
async def storage():
    """Scope hosted connections to the ASGI app. CLI scripts need no pool."""
    global _pool
    if not _DATABASE_URL or settings.POSTGRES_POOL_SIZE == 0:
        yield
        return

    from backend.postgres import pool
    async with pool(_DATABASE_URL, settings.POSTGRES_POOL_SIZE) as connections:
        _pool = connections
        try:
            yield
        finally:
            _pool = None


@asynccontextmanager
async def _db():
    """Async context manager for DB connections with WAL and FK enabled."""
    if _DATABASE_URL:
        from backend.postgres import connect
        async with connect(_DATABASE_URL, _pool, read_only=settings.ARCHIVE_ONLY) as connection:
            yield connection
        return
    try:
        if settings.ARCHIVE_ONLY:
            uri = Path(_DB_PATH).resolve().as_uri() + "?mode=ro"
            db = await aiosqlite.connect(uri, uri=True, timeout=10.0)
        else:
            db = await aiosqlite.connect(_DB_PATH, timeout=10.0)
    except Exception:
        logger.exception("Failed to connect to database at %s", _DB_PATH)
        raise
    db.row_factory = aiosqlite.Row
    try:
        if not settings.ARCHIVE_ONLY:
            await db.execute("PRAGMA journal_mode=WAL")
            await db.execute("PRAGMA foreign_keys=ON")
        yield db
    finally:
        await db.close()


async def init_db():
    """Create tables if they don't exist. Call once on startup."""
    if not _DATABASE_URL:
        Path(_DB_PATH).parent.mkdir(parents=True, exist_ok=True)

    async with _db() as db:
        await db.executescript("""
            CREATE TABLE IF NOT EXISTS videos (
                id TEXT PRIMARY KEY,
                youtube_url TEXT NOT NULL,
                title TEXT DEFAULT '',
                channel TEXT DEFAULT '',
                duration_seconds REAL DEFAULT 0,
                transcript_text TEXT DEFAULT '',
                overall_truth_percentage INTEGER DEFAULT 0,
                summary TEXT DEFAULT '',
                processing_time_seconds REAL DEFAULT 0,
                status TEXT DEFAULT 'processing',
                error TEXT,
                approval_status TEXT DEFAULT 'pending',
                created_at TEXT DEFAULT (datetime('now')),
                updated_at TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS claims (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                video_id TEXT REFERENCES videos(id),
                claim_index INTEGER,
                text TEXT,
                timestamp_seconds REAL DEFAULT 0,
                truth_percentage INTEGER DEFAULT 50,
                confidence REAL DEFAULT 0.5,
                reasoning TEXT DEFAULT '',
                category TEXT DEFAULT 'fact',
                attributed_to_creator INTEGER DEFAULT 1,
                created_at TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS claim_sources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                claim_id INTEGER REFERENCES claims(id),
                title TEXT DEFAULT '',
                url TEXT DEFAULT '',
                snippet TEXT DEFAULT ''
            );

            CREATE INDEX IF NOT EXISTS idx_videos_channel ON videos(channel);
            CREATE INDEX IF NOT EXISTS idx_videos_status ON videos(status);
            CREATE INDEX IF NOT EXISTS idx_videos_created_at ON videos(created_at);
            CREATE INDEX IF NOT EXISTS idx_videos_status_created ON videos(status, created_at);
            CREATE INDEX IF NOT EXISTS idx_videos_channel_status_created ON videos(channel, status, created_at);
            CREATE INDEX IF NOT EXISTS idx_claims_video_id ON claims(video_id);
            CREATE INDEX IF NOT EXISTS idx_claims_video_index ON claims(video_id, claim_index);
            CREATE INDEX IF NOT EXISTS idx_claim_sources_claim_id ON claim_sources(claim_id);
        """)

        # Migration: add ip_address column
        if _DATABASE_URL:
            await db.execute("ALTER TABLE videos ADD COLUMN IF NOT EXISTS ip_address TEXT DEFAULT ''")
        else:
            try:
                await db.execute("ALTER TABLE videos ADD COLUMN ip_address TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass  # column already exists

        await db.execute("CREATE INDEX IF NOT EXISTS idx_videos_ip_status_created ON videos(ip_address, status, created_at)")
        await db.commit()


# --- Videos ---


async def get_video(video_id: str) -> dict | None:
    """Return a video row as dict, or None."""
    async with _db() as db:
        async with db.execute(
            "SELECT * FROM videos WHERE id = ?", (video_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def create_video(video_id: str, youtube_url: str, *, ip_address: str = "", status: str = "processing") -> dict:
    """Insert a new video row."""
    async with _db() as db:
        try:
            await db.execute(
                "INSERT INTO videos (id, youtube_url, ip_address, status) VALUES (?, ?, ?, ?)",
                (video_id, youtube_url, ip_address, status),
            )
            await db.commit()
        except Exception:
            await db.rollback()
            raise
        return {"id": video_id, "youtube_url": youtube_url, "status": status}


async def update_video_status(video_id: str, status: str, error: str | None = None):
    """Set video status (processing/completed/failed) and optional error."""
    async with _db() as db:
        try:
            await db.execute(
                "UPDATE videos SET status = ?, error = ?, updated_at = datetime('now') WHERE id = ?",
                (status, error, video_id),
            )
            await db.commit()
        except Exception:
            await db.rollback()
            raise


async def update_video_results(
    video_id: str,
    *,
    title: str,
    channel: str,
    duration_seconds: float,
    transcript_text: str,
    overall_truth_percentage: int,
    summary: str,
    processing_time_seconds: float,
    claims_list: list[dict] | None = None,
):
    """Commit the completed snapshot together. An empty list clears old claims.

    Updating the parent first serializes retries for that video. Callers that
    only update metadata can omit claims_list to preserve the existing detail.
    """
    async with _db() as db:
        try:
            await db.execute(
                """UPDATE videos SET
                    title = ?, channel = ?, duration_seconds = ?,
                    transcript_text = ?, overall_truth_percentage = ?,
                    summary = ?, processing_time_seconds = ?,
                    status = 'completed', error = NULL, updated_at = datetime('now')
                WHERE id = ?""",
                (
                    title, channel, duration_seconds,
                    transcript_text, overall_truth_percentage,
                    summary, processing_time_seconds,
                    video_id,
                ),
            )
            if claims_list is not None:
                await _delete_claims(db, video_id)
                await _insert_claims(db, video_id, claims_list)
            await db.commit()
        except Exception:
            await db.rollback()
            raise


_LIST_COLUMNS = "id, title, channel, youtube_url, duration_seconds, overall_truth_percentage, summary, status, created_at"


async def get_public_video(video_id: str) -> dict | None:
    """Read completed metadata without loading transcripts, queue data or addresses."""
    async with _db() as db:
        async with db.execute(
            f"SELECT {_LIST_COLUMNS}, processing_time_seconds FROM videos "
            "WHERE id = ? AND status = 'completed'", (video_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def list_videos(status: str | None = None, *, limit: int = 0, offset: int = 0) -> list[dict]:
    """List videos with optional status filter, newest first. Supports pagination.

    Excludes large columns (transcript_text) for efficiency.
    """
    query = f"SELECT {_LIST_COLUMNS} FROM videos WHERE 1=1"
    params: list = []
    if status:
        query += " AND status = ?"
        params.append(status)
    query += " ORDER BY created_at DESC, id DESC"
    if limit > 0:
        query += " LIMIT ? OFFSET ?"
        params.extend([limit, offset])

    async with _db() as db:
        async with db.execute(query, params) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]


async def count_videos(status: str | None = None) -> int:
    """Count videos with optional status filter."""
    query = "SELECT COUNT(*) AS count FROM videos WHERE 1=1"
    params: list = []
    if status:
        query += " AND status = ?"
        params.append(status)

    async with _db() as db:
        async with db.execute(query, params) as cursor:
            row = await cursor.fetchone()
            return row["count"] if row else 0


async def count_videos_today() -> int:
    """Count processing or completed videos created today (excludes queued and failed)."""
    async with _db() as db:
        async with db.execute(
            "SELECT COUNT(*) AS count FROM videos WHERE status IN ('processing', 'completed') AND created_at >= date('now')"
        ) as cursor:
            row = await cursor.fetchone()
            return row["count"] if row else 0


async def count_videos_today_by_ip(ip: str) -> int:
    """Count non-failed videos submitted by a specific IP today."""
    async with _db() as db:
        async with db.execute(
            "SELECT COUNT(*) AS count FROM videos WHERE ip_address = ? AND status != 'failed' AND created_at >= date('now')",
            (ip,),
        ) as cursor:
            row = await cursor.fetchone()
            return row["count"] if row else 0


async def get_queued_videos(limit: int = 5) -> list[dict]:
    """Return oldest queued videos."""
    async with _db() as db:
        async with db.execute(
            "SELECT * FROM videos WHERE status = 'queued' ORDER BY created_at ASC LIMIT ?",
            (limit,),
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]


async def get_stale_processing_videos(stale_minutes: int = 10, limit: int = 5) -> list[dict]:
    """Return videos stuck in 'processing' for longer than stale_minutes."""
    async with _db() as db:
        async with db.execute(
            "SELECT * FROM videos WHERE status = 'processing' AND updated_at <= datetime('now', ? || ' minutes') ORDER BY updated_at ASC LIMIT ?",
            (f"-{stale_minutes}", limit),
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]


# --- Claims ---


async def _delete_claims(db, video_id: str):
    await db.execute(
        "DELETE FROM claim_sources WHERE claim_id IN (SELECT id FROM claims WHERE video_id = ?)",
        (video_id,),
    )
    await db.execute("DELETE FROM claims WHERE video_id = ?", (video_id,))


async def delete_claims_for_video(video_id: str):
    """Delete all claims and their sources for a video."""
    async with _db() as db:
        try:
            await _delete_claims(db, video_id)
            await db.commit()
        except Exception:
            await db.rollback()
            raise


async def _insert_claims(db, video_id: str, claims_list: list[dict]):
    # Batches stay under the 999-parameter limit of older SQLite builds.
    # Map IDs by claim_index. RETURNING does not guarantee row order.
    insert = """INSERT INTO claims (
        video_id, claim_index, text, timestamp_seconds,
        truth_percentage, confidence, reasoning, category
    ) VALUES """
    placeholders = "(?, ?, ?, ?, ?, ?, ?, ?)"
    for start in range(0, len(claims_list), 100):
        batch = claims_list[start:start + 100]
        indexed = list(enumerate(batch, start + 1))
        rows = [
            (video_id, idx, c.get("text", ""), c.get("timestamp_seconds", 0),
             c.get("truth_percentage", 50), c.get("confidence", 0.5),
             c.get("reasoning", ""), c.get("category", "fact"))
            for idx, c in indexed
        ]
        if _DATABASE_URL or sqlite3.sqlite_version_info >= (3, 35, 0):
            sql = insert + ", ".join([placeholders] * len(rows)) + " RETURNING id, claim_index"
            params = [value for row in rows for value in row]
            async with db.execute(sql, params) as cursor:
                ids = {r["claim_index"]: r["id"] for r in await cursor.fetchall()}
        else:
            ids = {}
            for row in rows:
                cursor = await db.execute(insert + placeholders, row)
                ids[row[1]] = cursor.lastrowid

        sources = [
            (ids[idx], s.get("title", ""), s.get("url", ""), s.get("snippet", ""))
            for idx, claim in indexed for s in claim.get("sources", [])
        ]
        for pos in range(0, len(sources), 200):
            chunk = sources[pos:pos + 200]
            await db.execute(
                "INSERT INTO claim_sources (claim_id, title, url, snippet) VALUES "
                + ", ".join(["(?, ?, ?, ?)"] * len(chunk)),
                [value for row in chunk for value in row],
            )


async def create_claims(video_id: str, claims_list: list[dict]):
    """Append claims and sources for a video, keeping each source with its claim."""
    if not claims_list:
        return
    async with _db() as db:
        try:
            await _insert_claims(db, video_id, claims_list)
            await db.commit()
        except Exception:
            await db.rollback()
            raise


async def get_claims_for_video(video_id: str) -> list[dict]:
    """Return claims with nested sources for a video."""
    async with _db() as db:
        async with db.execute(
            "SELECT * FROM claims WHERE video_id = ? ORDER BY claim_index",
            (video_id,),
        ) as cursor:
            claim_rows = await cursor.fetchall()

        if not claim_rows:
            return []

        claims_by_id = {}
        result = []
        for cr in claim_rows:
            claim = dict(cr)
            claim["sources"] = []
            claims_by_id[claim["id"]] = claim
            result.append(claim)

        claim_ids = list(claims_by_id.keys())
        placeholders = ",".join("?" for _ in claim_ids)
        async with db.execute(
            f"SELECT * FROM claim_sources WHERE claim_id IN ({placeholders}) ORDER BY id",
            claim_ids,
        ) as src_cursor:
            for src_row in await src_cursor.fetchall():
                src = dict(src_row)
                cid = src["claim_id"]
                if cid in claims_by_id:
                    claims_by_id[cid]["sources"].append(src)

        return result


async def get_claims_for_videos(video_ids: list[str]) -> dict[str, list[dict]]:
    """Return claims with nested sources for multiple videos in batch.

    Returns a dict mapping video_id -> list of claim dicts.
    """
    if not video_ids:
        return {}

    async with _db() as db:
        placeholders = ",".join("?" for _ in video_ids)

        # Fetch all claims for the given videos
        async with db.execute(
            f"SELECT * FROM claims WHERE video_id IN ({placeholders}) ORDER BY video_id, claim_index",
            video_ids,
        ) as cursor:
            claim_rows = await cursor.fetchall()

        if not claim_rows:
            return {vid: [] for vid in video_ids}

        # Collect claim IDs for source lookup
        claims_by_id = {}
        result: dict[str, list[dict]] = {vid: [] for vid in video_ids}
        for cr in claim_rows:
            claim = dict(cr)
            claim["sources"] = []
            claims_by_id[claim["id"]] = claim
            result[claim["video_id"]].append(claim)

        # Fetch all sources for these claims in one query
        claim_ids = list(claims_by_id.keys())
        src_placeholders = ",".join("?" for _ in claim_ids)
        async with db.execute(
            f"SELECT * FROM claim_sources WHERE claim_id IN ({src_placeholders})",
            claim_ids,
        ) as src_cursor:
            for src_row in await src_cursor.fetchall():
                src = dict(src_row)
                cid = src["claim_id"]
                if cid in claims_by_id:
                    claims_by_id[cid]["sources"].append(src)

        return result


async def get_claim_summaries_for_videos(video_ids: list[str]) -> dict[str, list[dict]]:
    """Return lightweight scoring-only claim rows for listing endpoints.

    Selects only (video_id, category, confidence, truth_percentage) ordered by
    (video_id, claim_index) so callers reuse _calculate_public_score with exact
    rounding parity to detail views, without reading claim text/reasoning or
    querying claim_sources.
    """
    if not video_ids:
        return {}

    unique_ids = list(dict.fromkeys(video_ids))
    placeholders = ",".join("?" for _ in unique_ids)
    result: dict[str, list[dict]] = {vid: [] for vid in unique_ids}

    async with _db() as db:
        async with db.execute(
            f"""SELECT video_id, category, confidence, truth_percentage
                FROM claims
                WHERE video_id IN ({placeholders})
                ORDER BY video_id, claim_index""",
            unique_ids,
        ) as cursor:
            for row in await cursor.fetchall():
                vid = row["video_id"]
                if vid in result:
                    result[vid].append({
                        "category": row["category"],
                        "confidence": row["confidence"],
                        "truth_percentage": row["truth_percentage"],
                    })

    return result


# --- Public queries ---


async def list_channels() -> list[dict]:
    """List channels with aggregate stats from completed videos."""
    async with _db() as db:
        async with db.execute(
            """SELECT channel, COUNT(*) as video_count,
                      AVG(overall_truth_percentage) as avg_score
               FROM videos
               WHERE status = 'completed' AND channel != '' AND channel != 'Unknown'
               GROUP BY channel
               ORDER BY video_count DESC, channel ASC
               LIMIT 500"""
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]


async def get_channel_videos(channel: str) -> list[dict]:
    """List completed videos for a specific channel."""
    async with _db() as db:
        async with db.execute(
            f"""SELECT {_LIST_COLUMNS} FROM videos
               WHERE channel = ? AND status = 'completed'
               ORDER BY created_at DESC, id DESC""",
            (channel,),
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]


async def get_stats() -> dict:
    """Get aggregate site statistics."""
    async with _db() as db:
        async with db.execute("""
            SELECT
                (SELECT COUNT(*) FROM videos WHERE status = 'completed') AS video_count,
                (SELECT COUNT(*) FROM claims WHERE video_id IN
                    (SELECT id FROM videos WHERE status = 'completed')) AS claim_count,
                (SELECT COUNT(DISTINCT channel) FROM videos
                    WHERE status = 'completed' AND channel != '' AND channel != 'Unknown') AS channel_count
        """) as c:
            row = await c.fetchone()
            return {
                "video_count": row["video_count"],
                "claim_count": row["claim_count"],
                "channel_count": row["channel_count"],
            }
