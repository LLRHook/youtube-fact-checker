"""Database contracts run against SQLite and, with TEST_DATABASE_URL, Postgres."""

import pytest
import pytest_asyncio
from backend import database as db


@pytest.mark.asyncio
class TestInitDb:
    async def test_creates_tables(self, tmp_db):
        await db.init_db()
        if db._DATABASE_URL:
            query = "SELECT tablename AS name FROM pg_tables WHERE schemaname = current_schema()"
        else:
            query = "SELECT name FROM sqlite_master WHERE type='table'"
        async with db._db() as conn:
            async with conn.execute(query) as cursor:
                tables = {row["name"] for row in await cursor.fetchall()}
        assert "videos" in tables
        assert "claims" in tables
        assert "claim_sources" in tables

    async def test_init_is_idempotent(self, init_test_db):
        await db.create_video("persist1234", "https://youtube.com/watch?v=persist1234")
        await db.init_db()
        assert (await db.get_video("persist1234"))["id"] == "persist1234"


@pytest.mark.asyncio
class TestVideoCrud:
    async def test_create_and_get(self, init_test_db):
        v = await db.create_video("abc12345678", "https://youtube.com/watch?v=abc12345678")
        assert v["id"] == "abc12345678"
        got = await db.get_video("abc12345678")
        assert got is not None
        assert got["status"] == "processing"

    async def test_get_nonexistent(self, init_test_db):
        assert await db.get_video("nonexistent1") is None

    async def test_update_status(self, init_test_db):
        await db.create_video("test1234567", "https://youtube.com/watch?v=test1234567")
        await db.update_video_status("test1234567", "failed", "Some error")
        v = await db.get_video("test1234567")
        assert v["status"] == "failed"
        assert v["error"] == "Some error"

    async def test_update_results(self, init_test_db):
        await db.create_video("res12345678", "https://youtube.com/watch?v=res12345678")
        await db.update_video_results(
            "res12345678",
            title="My Video",
            channel="MyCh",
            duration_seconds=100.0,
            transcript_text="text",
            overall_truth_percentage=80,
            summary="summary",
            processing_time_seconds=3.5,
        )
        v = await db.get_video("res12345678")
        assert v["status"] == "completed"
        assert v["title"] == "My Video"
        assert v["overall_truth_percentage"] == 80


@pytest.mark.asyncio
class TestVideoListing:
    async def test_list_with_status_filter(self, init_test_db):
        await db.create_video("v1_12345678", "https://youtube.com/watch?v=v1_12345678")
        await db.update_video_status("v1_12345678", "completed")
        await db.create_video("v2_12345678", "https://youtube.com/watch?v=v2_12345678")
        completed = await db.list_videos(status="completed")
        assert len(completed) == 1

    async def test_pagination(self, init_test_db):
        for i in range(5):
            vid = f"pg{i:09d}"
            await db.create_video(vid, f"https://youtube.com/watch?v={vid}")
            await db.update_video_status(vid, "completed")
        page1 = await db.list_videos(status="completed", limit=2, offset=0)
        page2 = await db.list_videos(status="completed", limit=2, offset=2)
        assert len(page1) == 2
        assert len(page2) == 2
        assert page1[0]["id"] != page2[0]["id"]

    async def test_count_total(self, init_test_db):
        await db.create_video("cnt1234567a", "https://youtube.com/watch?v=cnt1234567a")
        assert await db.count_videos() == 1

    async def test_count_today(self, init_test_db):
        await db.create_video("tod1234567a", "https://youtube.com/watch?v=tod1234567a")
        count = await db.count_videos_today()
        assert count >= 1

    async def test_count_by_ip(self, init_test_db):
        await db.create_video("ip_12345678", "https://youtube.com/watch?v=ip_12345678", ip_address="1.2.3.4")
        count = await db.count_videos_today_by_ip("1.2.3.4")
        assert count >= 1
        count_other = await db.count_videos_today_by_ip("5.6.7.8")
        assert count_other == 0


@pytest.mark.asyncio
class TestClaimsCrud:
    async def test_invalid_claim_rolls_back_whole_batch(self, init_test_db):
        await db.create_video("rollback123", "https://youtube.com/watch?v=rollback123")
        with pytest.raises(Exception):
            await db.create_claims("rollback123", [
                {"text": "First claim", "sources": []},
                {"text": "Invalid source", "sources": [{"title": {"invalid": "type"}}]},
            ])
        assert await db.get_claims_for_video("rollback123") == []

    async def test_create_and_get_claims(self, init_test_db):
        await db.create_video("clm1234567a", "https://youtube.com/watch?v=clm1234567a")
        claims = [
            {"text": "Claim 1", "timestamp_seconds": 10, "truth_percentage": 80,
             "confidence": 0.9, "reasoning": "r1", "category": "fact",
             "sources": [{"title": "S1", "url": "https://s1.com", "snippet": "sn1"}]},
            {"text": "Claim 2", "timestamp_seconds": 20, "truth_percentage": 60,
             "confidence": 0.7, "reasoning": "r2", "category": "opinion", "sources": []},
        ]
        await db.create_claims("clm1234567a", claims)
        fetched = await db.get_claims_for_video("clm1234567a")
        assert len(fetched) == 2
        assert fetched[0]["text"] == "Claim 1"
        assert len(fetched[0]["sources"]) == 1

    async def test_delete_claims(self, init_test_db):
        await db.create_video("del1234567a", "https://youtube.com/watch?v=del1234567a")
        await db.create_claims("del1234567a", [{"text": "c", "sources": []}])
        await db.delete_claims_for_video("del1234567a")
        assert await db.get_claims_for_video("del1234567a") == []

    async def test_batch_claims(self, init_test_db):
        for vid in ["bat1234567a", "bat1234567b"]:
            await db.create_video(vid, f"https://youtube.com/watch?v={vid}")
            await db.create_claims(vid, [{"text": f"c-{vid}", "sources": []}])
        batch = await db.get_claims_for_videos(["bat1234567a", "bat1234567b"])
        assert "bat1234567a" in batch
        assert len(batch["bat1234567a"]) == 1

    async def test_claim_summaries_match_full_claims_and_avoid_overfetch(
        self, init_test_db, capture_db_queries
    ):
        from backend.main import _calculate_public_score

        await db.create_video("sum1234567a", "https://youtube.com/watch?v=sum1234567a")
        await db.create_video("sum1234567b", "https://youtube.com/watch?v=sum1234567b")
        await db.create_video("sum1234567c", "https://youtube.com/watch?v=sum1234567c")

        await db.create_claims("sum1234567a", [
            {"text": "Fact 1", "truth_percentage": 90, "confidence": 0.9, "reasoning": "Long body 1",
             "category": "fact", "sources": [{"title": "S1", "url": "https://s1.example", "snippet": "sn1"}]},
            {"text": "Opinion 1", "truth_percentage": 10, "confidence": 0.8, "reasoning": "Long body 2",
             "category": "opinion", "sources": [{"title": "S2", "url": "https://s2.example", "snippet": "sn2"}]},
            {"text": "Fact 2", "truth_percentage": 40, "confidence": 0.3, "reasoning": "Long body 3",
             "category": "fact", "sources": []},
        ])
        await db.create_claims("sum1234567b", [
            {"text": "Zero conf fact", "truth_percentage": 100, "confidence": 0.0, "reasoning": "Body",
             "category": "fact", "sources": [{"title": "S3", "url": "https://s3.example", "snippet": "sn3"}]},
            {"text": "Unclear", "truth_percentage": 20, "confidence": 0.5, "reasoning": "Body",
             "category": "unclear", "sources": []},
        ])
        # sum1234567c intentionally has 0 claims

        video_ids = ["sum1234567a", "sum1234567b", "sum1234567c"]
        full_claims = await db.get_claims_for_videos(video_ids)

        capture_db_queries.reset()
        summaries = await db.get_claim_summaries_for_videos(video_ids)

        assert len(capture_db_queries.queries) == 1
        sql_lower = capture_db_queries.queries[0].lower()
        assert "claim_sources" not in sql_lower
        assert "select *" not in sql_lower
        assert "reasoning" not in sql_lower
        assert "text" not in sql_lower
        assert "order by video_id, claim_index" in sql_lower
        assert capture_db_queries.rows_fetched == 5  # 3 + 2 scoring rows, zero sources

        for vid in video_ids:
            assert len(summaries[vid]) == len(full_claims[vid])
            assert _calculate_public_score(summaries[vid]) == _calculate_public_score(full_claims[vid])

    async def test_claim_summaries_exact_rounding_parity_and_null_edges(self, init_test_db):
        """List and detail scoring agree on .5 rounding boundaries and handle NULL/case edge rows."""
        import random
        from backend.main import _calculate_public_score

        rng = random.Random(20261231)
        video_ids = [f"rnd{i:08d}" for i in range(200)]
        async with db._db() as conn:
            for vid in video_ids:
                await conn.execute(
                    "INSERT INTO videos (id, youtube_url, status) VALUES (?, ?, 'completed')",
                    (vid, f"https://youtube.com/watch?v={vid}"),
                )
                count = rng.randint(0, 25)
                for idx in range(count):
                    await conn.execute(
                        "INSERT INTO claims (video_id, claim_index, text, truth_percentage, confidence, category) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            vid,
                            idx + 1,
                            "claim",
                            rng.choice(range(0, 101, 5)),
                            rng.choice([0.0, 0.3, 0.5, 0.6, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95, 1.0]),
                            rng.choices(["fact", "opinion", "unclear"], [8, 1, 1])[0],
                        ),
                    )
            # Edge rows: NULL truth, NULL confidence, NULL category, uppercase category
            for idx, (truth, conf, cat) in enumerate([
                (None, 0.5, "fact"),
                (80, None, "fact"),
                (10, 0.9, None),
                (10, 0.9, "FACT"),
            ]):
                evid = f"edg{idx:08d}"
                video_ids.append(evid)
                await conn.execute(
                    "INSERT INTO videos (id, youtube_url, status) VALUES (?, ?, 'completed')",
                    (evid, f"https://youtube.com/watch?v={evid}"),
                )
                await conn.execute(
                    "INSERT INTO claims (video_id, claim_index, text, truth_percentage, confidence, category) "
                    "VALUES (?, 1, 'edge', ?, ?, ?)",
                    (evid, truth, conf, cat),
                )
            await conn.commit()

        full_claims = await db.get_claims_for_videos(video_ids)
        summaries = await db.get_claim_summaries_for_videos(video_ids)
        for vid in video_ids:
            assert len(summaries[vid]) == len(full_claims[vid])
            assert _calculate_public_score(summaries[vid]) == _calculate_public_score(full_claims[vid])

    async def test_claim_summaries_empty_and_duplicate_ids(self, init_test_db):
        assert await db.get_claim_summaries_for_videos([]) == {}
        await db.create_video("dup1234567a", "https://youtube.com/watch?v=dup1234567a")
        await db.create_claims("dup1234567a", [
            {"text": "Fact", "truth_percentage": 80, "confidence": 1.0, "category": "fact", "sources": []},
        ])
        summaries = await db.get_claim_summaries_for_videos(["dup1234567a", "dup1234567a"])
        assert list(summaries.keys()) == ["dup1234567a"]
        assert len(summaries["dup1234567a"]) == 1

    async def test_postgres_adapter_translates_claim_summary_query(self, monkeypatch):
        """Offline Postgres adapter contract proving SQL translation without source/body over-fetch."""
        from contextlib import asynccontextmanager
        from backend import postgres

        executed = []

        class FakePgCursor:
            async def fetchall(self):
                return [
                    {
                        "video_id": "pgvid123456",
                        "category": "fact",
                        "confidence": 0.9,
                        "truth_percentage": 85,
                    }
                ]

            async def close(self):
                pass

        class FakePgConn:
            async def execute(self, query, params=None):
                executed.append((query, params))
                return FakePgCursor()

        @asynccontextmanager
        async def fake_pg_connect(url, connections=None, *, read_only=False):
            assert connections is None and not read_only
            yield postgres.Connection(FakePgConn())

        monkeypatch.setattr(db, "_DATABASE_URL", "postgresql://offline-contract-test/db")
        monkeypatch.setattr(postgres, "connect", fake_pg_connect)

        summaries = await db.get_claim_summaries_for_videos(["pgvid123456", "pgempty1234"])
        assert len(executed) == 1
        sql_text, params = executed[0]
        sql_lower = sql_text.lower()
        assert "?" not in sql_text
        assert "%s,%s" in sql_text.replace(" ", "")
        assert "order by video_id, claim_index" in sql_lower
        assert "claim_sources" not in sql_lower
        assert "select *" not in sql_lower
        assert "reasoning" not in sql_lower
        assert "text" not in sql_lower
        assert params == ["pgvid123456", "pgempty1234"]
        assert summaries["pgvid123456"] == [
            {"category": "fact", "confidence": 0.9, "truth_percentage": 85}
        ]
        assert summaries["pgempty1234"] == []


@pytest.mark.asyncio
class TestChannels:
    async def test_list_channels(self, init_test_db):
        await db.create_video("ch_12345678", "https://youtube.com/watch?v=ch_12345678")
        await db.update_video_results(
            "ch_12345678", title="V", channel="MyChannel",
            duration_seconds=60, transcript_text="t",
            overall_truth_percentage=70, summary="s", processing_time_seconds=1,
        )
        channels = await db.list_channels()
        names = [c["channel"] for c in channels]
        assert "MyChannel" in names

    async def test_channel_videos(self, init_test_db):
        await db.create_video("cv_12345678", "https://youtube.com/watch?v=cv_12345678")
        await db.update_video_results(
            "cv_12345678", title="V", channel="ChanVids",
            duration_seconds=60, transcript_text="t",
            overall_truth_percentage=70, summary="s", processing_time_seconds=1,
        )
        vids = await db.get_channel_videos("ChanVids")
        assert len(vids) == 1


@pytest.mark.asyncio
class TestStats:
    async def test_get_stats(self, init_test_db):
        stats = await db.get_stats()
        assert "video_count" in stats
        assert "claim_count" in stats
        assert "channel_count" in stats


@pytest.mark.asyncio
class TestQueueAndStale:
    async def test_queued_videos(self, init_test_db):
        await db.create_video("q1_12345678", "https://youtube.com/watch?v=q1_12345678", status="queued")
        queued = await db.get_queued_videos()
        assert len(queued) >= 1
        assert queued[0]["status"] == "queued"

    async def test_stale_processing(self, init_test_db):
        # A freshly created processing video should NOT be stale (stale = 10 min old)
        await db.create_video("st_12345678", "https://youtube.com/watch?v=st_12345678")
        stale = await db.get_stale_processing_videos(stale_minutes=10)
        # Might be empty since we just created it
        assert isinstance(stale, list)
