"""Integration tests for /api/videos, /api/health, /api/stats endpoints."""

import pytest
from backend import database as db


@pytest.mark.asyncio
class TestVideosEndpoint:
    async def test_list_empty(self, client, init_test_db):
        resp = await client.get("/api/videos")
        assert resp.status_code == 200
        data = resp.json()
        assert data["items"] == []
        assert data["total"] == 0

    async def test_list_with_data(self, client, seed_video):
        resp = await client.get("/api/videos")
        data = resp.json()
        assert data["total"] == 1
        assert len(data["items"]) == 1
        assert data["items"][0]["title"] == "Test Video"

    async def test_pagination(self, client, init_test_db):
        for i in range(3):
            vid = f"pv{i:09d}"
            await db.create_video(vid, f"https://youtube.com/watch?v={vid}")
            await db.update_video_results(
                vid, title=f"V{i}", channel="Ch",
                duration_seconds=60, transcript_text="t",
                overall_truth_percentage=50, summary="s", processing_time_seconds=1,
            )
        resp = await client.get("/api/videos?page=1&limit=2")
        data = resp.json()
        assert len(data["items"]) == 2
        assert data["pages"] == 2

    async def test_page_clamping(self, client, init_test_db):
        resp = await client.get("/api/videos?page=999")
        data = resp.json()
        assert data["page"] >= 1

    async def test_video_detail(self, client, seed_video):
        resp = await client.get(f"/api/videos/{seed_video}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["title"] == "Test Video"
        assert len(data["claims"]) == 2

    async def test_video_not_found(self, client, init_test_db):
        resp = await client.get("/api/videos/xxxxxxxxxxx")
        assert resp.status_code == 404

    async def test_processing_returns_404(self, client, init_test_db):
        await db.create_video("proc1234567", "https://youtube.com/watch?v=proc1234567")
        resp = await client.get("/api/videos/proc1234567")
        assert resp.status_code == 404

    async def test_list_videos_avoids_source_and_body_overfetch_and_preserves_detail(
        self, client, init_test_db, capture_db_queries
    ):
        for i in range(3):
            vid = f"ov{i:09d}"
            await db.create_video(vid, f"https://youtube.com/watch?v={vid}")
            await db.update_video_results(
                vid, title=f"Video {i}", channel="ScopedCh",
                duration_seconds=90, transcript_text="Full transcript body",
                overall_truth_percentage=80, summary="Summary", processing_time_seconds=2.0,
            )
            if i < 2:
                await db.create_claims(vid, [
                    {
                        "text": f"Factual claim {i}",
                        "timestamp_seconds": 10,
                        "truth_percentage": 80 + i * 10,
                        "confidence": 1.0,
                        "reasoning": f"Detailed reasoning {i}",
                        "category": "fact",
                        "sources": [
                            {"title": "Src A", "url": f"https://example.com/{i}/a", "snippet": "Snippet A"},
                            {"title": "Src B", "url": f"https://example.com/{i}/b", "snippet": "Snippet B"},
                        ],
                    },
                    {
                        "text": f"Opinion {i}",
                        "timestamp_seconds": 25,
                        "truth_percentage": 10,
                        "confidence": 1.0,
                        "reasoning": "Opinion reasoning",
                        "category": "opinion",
                        "sources": [],
                    },
                ])

        capture_db_queries.reset()
        resp = await client.get("/api/videos?page=1&limit=2")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 3
        assert data["pages"] == 2
        assert len(data["items"]) == 2
        assert [item["id"] for item in data["items"]] == ["ov000000002", "ov000000001"]
        assert data["items"][0]["claim_count"] == 0
        assert data["items"][0]["public_score"] == 50
        assert data["items"][1]["claim_count"] == 2
        assert data["items"][1]["public_score"] == 90

        # Listing path must never touch claim_sources or claim body columns
        assert all("claim_sources" not in q.lower() for q in capture_db_queries.queries)
        assert all("select * from claims" not in q.lower() for q in capture_db_queries.queries)
        assert all("reasoning" not in q.lower() for q in capture_db_queries.queries)

        # Detail endpoint must still return full claim text, reasoning, and nested sources
        detail_resp = await client.get("/api/videos/ov000000001")
        assert detail_resp.status_code == 200
        detail = detail_resp.json()
        assert detail["public_score"] == 90
        assert len(detail["claims"]) == 2
        assert detail["claims"][0]["reasoning"] == "Detailed reasoning 1"
        assert len(detail["claims"][0]["sources"]) == 2


@pytest.mark.asyncio
class TestHealthAndStats:
    async def test_health(self, client):
        resp = await client.get("/api/health")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"

    async def test_stats(self, client, init_test_db):
        resp = await client.get("/api/stats")
        assert resp.status_code == 200
        data = resp.json()
        assert "video_count" in data
