"""Integration tests for /api/channels endpoints."""

import pytest
from backend import database as db


@pytest.mark.asyncio
class TestChannelsEndpoint:
    async def test_list_channels(self, client, seed_video):
        resp = await client.get("/api/channels")
        assert resp.status_code == 200
        data = resp.json()
        channels = [c["channel"] for c in data]
        assert "TestChannel" in channels

    async def test_excludes_unknown(self, client, init_test_db):
        await db.create_video("unk1234567a", "https://youtube.com/watch?v=unk1234567a")
        await db.update_video_results(
            "unk1234567a", title="V", channel="Unknown",
            duration_seconds=60, transcript_text="t",
            overall_truth_percentage=50, summary="s", processing_time_seconds=1,
        )
        resp = await client.get("/api/channels")
        data = resp.json()
        channels = [c["channel"] for c in data]
        assert "Unknown" not in channels

    async def test_channel_detail(self, client, seed_video):
        resp = await client.get("/api/channels/TestChannel")
        assert resp.status_code == 200
        data = resp.json()
        assert data["channel"] == "TestChannel"
        assert data["video_count"] == 1

    async def test_channel_not_found(self, client, init_test_db):
        resp = await client.get("/api/channels/NonexistentChannel")
        assert resp.status_code == 404

    async def test_invalid_channel_name_too_long(self, client, init_test_db):
        resp = await client.get(f"/api/channels/{'x' * 201}")
        assert resp.status_code == 400

    async def test_path_traversal_blocked(self, client, init_test_db):
        # URL-encoded slashes may be decoded differently by routers,
        # but either 400 (validation) or 404 (no videos) is acceptable
        resp = await client.get("/api/channels/..%2F..%2Fetc%2Fpasswd")
        assert resp.status_code in (400, 404)

    async def test_channel_detail_avoids_source_and_body_overfetch(
        self, client, init_test_db, capture_db_queries
    ):
        for i, (truth, has_claims) in enumerate([(80, True), (100, True), (50, False)]):
            vid = f"chv{i:08d}"
            await db.create_video(vid, f"https://youtube.com/watch?v={vid}")
            await db.update_video_results(
                vid, title=f"Channel Video {i}", channel="FastChannel",
                duration_seconds=120, transcript_text="Transcript",
                overall_truth_percentage=truth, summary="Summary", processing_time_seconds=1.5,
            )
            if has_claims:
                await db.create_claims(vid, [
                    {
                        "text": f"Fact {i}",
                        "timestamp_seconds": 5,
                        "truth_percentage": truth,
                        "confidence": 0.9,
                        "reasoning": f"Reasoning {i}",
                        "category": "fact",
                        "sources": [
                            {"title": "Source", "url": f"https://example.com/ch/{i}", "snippet": "Snippet"},
                        ],
                    },
                    {
                        "text": f"Opinion {i}",
                        "timestamp_seconds": 15,
                        "truth_percentage": 0,
                        "confidence": 0.9,
                        "reasoning": "Opinion",
                        "category": "opinion",
                        "sources": [],
                    },
                ])

        capture_db_queries.reset()
        resp = await client.get("/api/channels/FastChannel")
        assert resp.status_code == 200
        data = resp.json()
        assert data["channel"] == "FastChannel"
        assert data["video_count"] == 3
        assert [v["id"] for v in data["videos"]] == ["chv00000002", "chv00000001", "chv00000000"]
        assert [(v["public_score"], v["claim_count"]) for v in data["videos"]] == [
            (50, 0),
            (100, 2),
            (80, 2),
        ]
        assert data["avg_score"] == round((50 + 100 + 80) / 3, 1)

        assert all("claim_sources" not in q.lower() for q in capture_db_queries.queries)
        assert all("select * from claims" not in q.lower() for q in capture_db_queries.queries)
        assert all("reasoning" not in q.lower() for q in capture_db_queries.queries)
