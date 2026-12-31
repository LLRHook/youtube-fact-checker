"""Deterministic offline pipeline test exercising transcript -> claims -> fact-check."""

import json
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.config import settings
from backend.main import _calculate_public_score
from backend.services.claim_extractor import extract_claims
from backend.services.fact_checker import fact_check_all_claims
from backend.services.search_service import SearchResult
from backend.services.transcript_service import extract_transcript


@pytest.mark.asyncio
async def test_offline_synthetic_pipeline_bounds_work_and_preserves_quality():
    """Verify end-to-end transcript compaction, claim grouping, query coalescing, and batch eval."""
    long_prefix = (
        "According to the 2024 Global Renewable Energy Outlook published by the "
        "International Energy Agency, solar photovoltaic capacity additions exceeded "
        "four hundred gigawatts worldwide across residential utility and industrial"
    )
    assert len(long_prefix) > 200

    synthetic_claims = [
        {"text": "Water boils at 100 degrees Celsius at sea level.", "timestamp_seconds": 5, "category": "fact"},
        {"text": "The speed of light in vacuum is 299,792 km/s.", "timestamp_seconds": 20, "category": "fact"},
        {"text": "Goldfish only have a three second memory.", "timestamp_seconds": 35, "category": "fact"},
        {"text": "Sharks do not have mineralized bones.", "timestamp_seconds": 50, "category": "fact"},
        {"text": "Venus rotates opposite to most planets.", "timestamp_seconds": 65, "category": "fact"},
        # 2 canonical restatements
        {"text": "water boils at 100 degrees celsius at sea level", "timestamp_seconds": 90, "category": "fact"},
        {"text": '"Goldfish only have a three second memory!"', "timestamp_seconds": 105, "category": "fact"},
        # 2 distinct long claims sharing the same 200-char query prefix
        {"text": f"{long_prefix} installations in 2024.", "timestamp_seconds": 120, "category": "fact"},
        {"text": f"{long_prefix} markets in 2024.", "timestamp_seconds": 140, "category": "fact"},
    ]

    # Build noisy synthetic auto-caption entries with newlines, markers, and consecutive duplicates
    raw_entries = []
    t = 0.0
    for idx, claim in enumerate(synthetic_claims):
        if idx % 3 == 0:
            raw_entries.append(SimpleNamespace(text="[Music]", start=t, duration=1.0))
            t += 1.0
        words = claim["text"].split()
        for j in range(0, len(words), 3):
            chunk = " ".join(words[j : j + 3])
            rendered = chunk.replace(" ", "\n", 1) if j == 0 and " " in chunk else chunk
            raw_entries.append(SimpleNamespace(text=rendered, start=t, duration=1.5))
            t += 1.5
            if j == 3:
                raw_entries.append(SimpleNamespace(text=chunk, start=t, duration=1.0))
                t += 1.0
        t += 1.5

    ytt_instance = MagicMock()
    ytt_instance.fetch.return_value = raw_entries

    with patch("backend.services.transcript_service.get_video_info") as mock_info, \
         patch("backend.services.transcript_service.YouTubeTranscriptApi", return_value=ytt_instance):
        mock_info.return_value = {"title": "Synthetic Pipeline Test", "duration": 180, "channel": "OfflineLab"}
        transcript = extract_transcript("https://www.youtube.com/watch?v=OffPipe0001")

    # Consecutive duplicates and [Music] markers were stripped
    assert len(transcript.segments) < len(raw_entries) - 10
    assert "\n" not in transcript.full_text

    # Stubbed claim extraction verifies compacted prompt and unchanged model ID
    sync_client = MagicMock()
    captured_extract = {}

    def fake_extract(**kwargs):
        captured_extract["model"] = kwargs["model"]
        captured_extract["prompt"] = kwargs["messages"][0]["content"]
        block = MagicMock()
        block.text = json.dumps(synthetic_claims)
        resp = MagicMock()
        resp.content = [block]
        return resp

    sync_client.messages.create.side_effect = fake_extract

    with patch("backend.services.claim_extractor._get_anthropic_client", return_value=sync_client):
        extracted = extract_claims(
            transcript.full_text,
            segments=transcript.segments,
            max_duration_seconds=transcript.duration_seconds,
        )

    assert captured_extract["model"] == settings.CLAUDE_MODEL
    timestamp_tags = re.findall(r"\[\d{2}:\d{2}\]", captured_extract["prompt"])
    assert len(timestamp_tags) < len(transcript.segments) // 2

    # Stubbed search + async LLM evaluation
    search_calls = []

    async def fake_search(query: str, num_results: int = 5):
        search_calls.append(query)
        return [
            SearchResult(f"Src {i + 1}", f"https://example.org/{len(search_calls)}/{i + 1}", f"Evidence {i + 1}")
            for i in range(num_results)
        ]

    eval_models = []
    eval_prompts = []
    async_client = MagicMock()

    async def fake_eval(**kwargs):
        eval_models.append(kwargs["model"])
        user_text = kwargs["messages"][0]["content"]
        eval_prompts.append(user_text)
        m = re.search(r'Claim: "(.*?)"\n\nSearch Results:', user_text, re.DOTALL)
        assert m is not None
        ctext = m.group(1).lower()
        pct = 10 if "goldfish" in ctext else 95
        payload = {
            "truth_percentage": pct,
            "confidence": 0.9,
            "reasoning": f"Evaluated isolated claim: {ctext[:40]}.",
            "category": "fact",
        }
        block = MagicMock()
        block.text = json.dumps(payload)
        resp = MagicMock()
        resp.content = [block]
        return resp

    async_client.messages.create = AsyncMock(side_effect=fake_eval)

    progress_events = []
    with patch("backend.services.fact_checker.search_brave", side_effect=fake_search), \
         patch("backend.services.fact_checker._get_anthropic_client", return_value=async_client):
        checked = await fact_check_all_claims(
            extracted, on_progress=lambda c, total: progress_events.append((c, total))
        )

    # 9 input claims -> 7 unique canonical claims -> 6 unique search queries -> 7 isolated LLM calls
    assert len(checked) == 9
    assert len(search_calls) == 6
    assert async_client.messages.create.await_count == 7
    assert set(eval_models) == {settings.CLAUDE_MODEL}
    # Every evaluation prompt contains only a single isolated claim (no cross-claim mixing)
    assert all(p.count('Claim: "') == 1 for p in eval_prompts)
    assert all(len(c["sources"]) == settings.SEARCH_RESULTS_PER_CLAIM for c in checked)
    assert progress_events == [(i, 9) for i in range(1, 10)]

    # Verify exact per-claim verdicts and overall accuracy score
    # 7 claims @ 95% + 2 goldfish claims @ 10% -> (7*95 + 2*10)/9 = 685/9 = 76.11 -> 76
    assert _calculate_public_score(checked) == 76
    assert checked[2]["truth_percentage"] == 10
    assert checked[6]["truth_percentage"] == 10
    assert checked[6]["timestamp_seconds"] == 105
