"""Tests for backend.services.fact_checker."""

import asyncio
import json
import re
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.config import settings
from backend.services.fact_checker import (
    TRUTH_SCORING_SYSTEM,
    fact_check_all_claims,
    fact_check_claim,
)
from backend.services.search_service import SearchResult


def _mock_search_results():
    return [
        SearchResult("Source 1", "https://example.com/1", "snippet 1"),
        SearchResult("Source 2", "https://example.com/2", "snippet 2"),
    ]


def _make_async_llm_response(text: str):
    block = MagicMock()
    block.text = text
    resp = MagicMock()
    resp.content = [block]
    return resp


class TestFactCheckClaim:
    @pytest.mark.asyncio
    @patch("backend.services.fact_checker._get_anthropic_client")
    @patch("backend.services.fact_checker.search_brave", new_callable=AsyncMock)
    async def test_success(self, mock_search, mock_get_client):
        mock_search.return_value = _mock_search_results()
        client = MagicMock()
        mock_get_client.return_value = client
        client.messages.create = AsyncMock(return_value=_make_async_llm_response(
            '{"truth_percentage": 85, "confidence": 0.9, "reasoning": "Well supported.", "category": "fact"}'
        ))
        result = await fact_check_claim("The Earth is round")
        assert result["truth_percentage"] == 85
        assert result["confidence"] == 0.9
        assert len(result["sources"]) == 2
        assert result["category"] == "fact"

    @pytest.mark.asyncio
    @patch("backend.services.fact_checker._get_anthropic_client")
    @patch("backend.services.fact_checker.search_brave", new_callable=AsyncMock)
    async def test_search_failure_fallback(self, mock_search, mock_get_client):
        mock_search.side_effect = RuntimeError("Search failed")
        result = await fact_check_claim("Some claim")
        assert result["truth_percentage"] == 50
        assert result["confidence"] == 0.2
        assert result["category"] == "unclear"

    @pytest.mark.asyncio
    @patch("backend.services.fact_checker._get_anthropic_client")
    @patch("backend.services.fact_checker.search_brave", new_callable=AsyncMock)
    async def test_llm_failure_fallback(self, mock_search, mock_get_client):
        mock_search.return_value = _mock_search_results()
        client = MagicMock()
        mock_get_client.return_value = client
        client.messages.create = AsyncMock(side_effect=Exception("LLM error"))
        result = await fact_check_claim("Some claim")
        assert result["truth_percentage"] == 50
        assert result["confidence"] == 0.2

    @pytest.mark.asyncio
    async def test_empty_claim(self):
        result = await fact_check_claim("")
        assert result["truth_percentage"] == 50
        assert result["confidence"] == 0.1
        assert result["category"] == "unclear"

    @pytest.mark.asyncio
    @patch("backend.services.fact_checker._get_anthropic_client")
    @patch("backend.services.fact_checker.search_brave", new_callable=AsyncMock)
    async def test_invalid_category(self, mock_search, mock_get_client):
        mock_search.return_value = _mock_search_results()
        client = MagicMock()
        mock_get_client.return_value = client
        client.messages.create = AsyncMock(return_value=_make_async_llm_response(
            '{"truth_percentage": 50, "confidence": 0.5, "reasoning": "test", "category": "invalid"}'
        ))
        result = await fact_check_claim("test")
        assert result["category"] == "fact"

    @pytest.mark.asyncio
    @patch("backend.services.fact_checker._get_anthropic_client")
    @patch("backend.services.fact_checker.search_brave", new_callable=AsyncMock)
    async def test_truth_clamped(self, mock_search, mock_get_client):
        mock_search.return_value = _mock_search_results()
        client = MagicMock()
        mock_get_client.return_value = client
        client.messages.create = AsyncMock(return_value=_make_async_llm_response(
            '{"truth_percentage": 150, "confidence": 2.0, "reasoning": "test", "category": "fact"}'
        ))
        result = await fact_check_claim("test")
        assert 0 <= result["truth_percentage"] <= 100
        assert 0.0 <= result["confidence"] <= 1.0

    @pytest.mark.asyncio
    @patch("backend.services.fact_checker._get_anthropic_client")
    @patch("backend.services.fact_checker.search_brave", new_callable=AsyncMock)
    async def test_source_dedup(self, mock_search, mock_get_client):
        mock_search.return_value = [
            SearchResult("S1", "https://example.com/same", "a"),
            SearchResult("S2", "https://example.com/same", "b"),
        ]
        client = MagicMock()
        mock_get_client.return_value = client
        client.messages.create = AsyncMock(return_value=_make_async_llm_response(
            '{"truth_percentage": 80, "confidence": 0.8, "reasoning": "ok", "category": "fact"}'
        ))
        result = await fact_check_claim("test")
        assert len(result["sources"]) == 1

    @pytest.mark.asyncio
    @patch("backend.services.fact_checker._get_anthropic_client")
    @patch("backend.services.fact_checker.search_brave", new_callable=AsyncMock)
    async def test_unsafe_url_filtered(self, mock_search, mock_get_client):
        mock_search.return_value = [
            SearchResult("Good", "https://example.com", "ok"),
            SearchResult("Bad", "javascript:alert(1)", "xss"),
        ]
        client = MagicMock()
        mock_get_client.return_value = client
        client.messages.create = AsyncMock(return_value=_make_async_llm_response(
            '{"truth_percentage": 80, "confidence": 0.8, "reasoning": "ok", "category": "fact"}'
        ))
        result = await fact_check_claim("test")
        assert len(result["sources"]) == 1
        assert result["sources"][0]["url"] == "https://example.com"


class TestFactCheckAllClaims:
    @pytest.mark.asyncio
    @patch("backend.services.fact_checker._get_anthropic_client")
    @patch("backend.services.fact_checker.search_brave", new_callable=AsyncMock)
    async def test_all_succeed(self, mock_search, mock_get_client):
        mock_search.return_value = _mock_search_results()
        client = MagicMock()
        mock_get_client.return_value = client
        client.messages.create = AsyncMock(return_value=_make_async_llm_response(
            '{"truth_percentage": 80, "confidence": 0.8, "reasoning": "ok", "category": "fact"}'
        ))
        claims = [{"text": "claim1"}, {"text": "claim2"}]
        results = await fact_check_all_claims(claims)
        assert len(results) == 2
        assert results[0]["text"] == "claim1"
        assert results[1]["text"] == "claim2"
        assert all(r["truth_percentage"] == 80 for r in results)

    @pytest.mark.asyncio
    @patch("backend.services.fact_checker._get_anthropic_client")
    @patch("backend.services.fact_checker.search_brave", new_callable=AsyncMock)
    async def test_progress_callback(self, mock_search, mock_get_client):
        mock_search.return_value = _mock_search_results()
        client = MagicMock()
        mock_get_client.return_value = client
        client.messages.create = AsyncMock(return_value=_make_async_llm_response(
            '{"truth_percentage": 80, "confidence": 0.8, "reasoning": "ok", "category": "fact"}'
        ))
        progress_calls = []
        claims = [{"text": "c1"}, {"text": "c2"}]
        await fact_check_all_claims(claims, on_progress=lambda c, t: progress_calls.append((c, t)))
        assert progress_calls == [(1, 2), (2, 2)]

    @pytest.mark.asyncio
    @patch("backend.services.fact_checker._get_anthropic_client")
    @patch("backend.services.fact_checker.search_brave", new_callable=AsyncMock)
    async def test_one_exception(self, mock_search, mock_get_client):
        async def search_side_effect(query, num_results=5):
            if query == "bad":
                raise RuntimeError("boom")
            return _mock_search_results()

        mock_search.side_effect = search_side_effect
        client = MagicMock()
        mock_get_client.return_value = client
        client.messages.create = AsyncMock(return_value=_make_async_llm_response(
            '{"truth_percentage": 80, "confidence": 0.8, "reasoning": "ok", "category": "fact"}'
        ))
        claims = [{"text": "good"}, {"text": "bad"}]
        results = await fact_check_all_claims(claims)
        assert len(results) == 2
        assert results[0]["truth_percentage"] == 80
        assert results[1]["category"] == "unclear"
        assert results[1]["confidence"] == 0.2

    @pytest.mark.asyncio
    @patch("backend.services.fact_checker._get_anthropic_client")
    @patch("backend.services.fact_checker.search_brave", new_callable=AsyncMock)
    async def test_order_preserved(self, mock_search, mock_get_client):
        mock_search.return_value = _mock_search_results()
        client = MagicMock()
        mock_get_client.return_value = client

        async def fake_create(**kwargs):
            user_text = kwargs["messages"][0]["content"]
            m = re.search(r'Claim: "(c\d+)"', user_text)
            assert m is not None
            label = m.group(1)
            return _make_async_llm_response(json.dumps({
                "truth_percentage": int(label[-1]) * 10,
                "confidence": 0.5,
                "reasoning": label,
                "category": "fact",
            }))

        client.messages.create = AsyncMock(side_effect=fake_create)
        claims = [{"text": "c1"}, {"text": "c2"}, {"text": "c3"}]
        results = await fact_check_all_claims(claims)
        assert [r["truth_percentage"] for r in results] == [10, 20, 30]


class TestPipelineOptimizations:
    @pytest.mark.asyncio
    @patch("backend.services.fact_checker._get_anthropic_client")
    @patch("backend.services.fact_checker.search_brave", new_callable=AsyncMock)
    async def test_canonical_claim_grouping_deduplicates_search_and_llm(self, mock_search, mock_get_client):
        mock_search.return_value = _mock_search_results()
        client = MagicMock()
        mock_get_client.return_value = client
        client.messages.create = AsyncMock(return_value=_make_async_llm_response(
            '{"truth_percentage": 92, "confidence": 0.9, "reasoning": "Confirmed.", "category": "fact"}'
        ))

        claims = [
            {"text": "The Earth orbits the Sun.", "timestamp_seconds": 10},
            {"text": "  the earth orbits the sun  ", "timestamp_seconds": 75},
            {"text": '"The Earth orbits the Sun!"', "timestamp_seconds": 140},
        ]
        progress_calls = []
        results = await fact_check_all_claims(
            claims, on_progress=lambda c, t: progress_calls.append((c, t))
        )

        # Only 1 search + 1 isolated LLM call for 3 canonical duplicates
        assert mock_search.await_count == 1
        assert client.messages.create.await_count == 1
        assert len(results) == 3
        assert [r["timestamp_seconds"] for r in results] == [10, 75, 140]
        assert [r["text"] for r in results] == [c["text"] for c in claims]
        assert all(r["truth_percentage"] == 92 for r in results)
        assert progress_calls == [(1, 3), (2, 3), (3, 3)]

        # Sources must be cloned (no shared mutable list/dict aliasing)
        results[0]["sources"][0]["title"] = "Mutated"
        assert results[1]["sources"][0]["title"] == "Source 1"

    @pytest.mark.asyncio
    @patch("backend.services.fact_checker._get_anthropic_client")
    @patch("backend.services.fact_checker.search_brave", new_callable=AsyncMock)
    async def test_shared_search_query_coalesced_across_distinct_long_claims(self, mock_search, mock_get_client):
        prefix = (
            "According to the 2024 Global Renewable Energy Outlook published by the "
            "International Energy Agency solar photovoltaic capacity additions exceeded "
            "four hundred gigawatts worldwide across residential utility and industrial"
        )
        assert len(prefix) > 200
        claims = [
            {"text": f"{prefix} installations in 2024.", "timestamp_seconds": 10},
            {"text": f"{prefix} markets during 2024.", "timestamp_seconds": 25},
        ]

        mock_search.return_value = _mock_search_results()
        client = MagicMock()
        mock_get_client.return_value = client

        async def fake_create(**kwargs):
            user_text = kwargs["messages"][0]["content"]
            if "installations in 2024" in user_text:
                return _make_async_llm_response(
                    '{"truth_percentage": 85, "confidence": 0.8, "reasoning": "Claim 0.", "category": "fact"}'
                )
            return _make_async_llm_response(
                '{"truth_percentage": 75, "confidence": 0.7, "reasoning": "Claim 1.", "category": "fact"}'
            )

        client.messages.create = AsyncMock(side_effect=fake_create)

        results = await fact_check_all_claims(claims)

        # Distinct claims share the truncated 200-char search query -> 1 search, 2 isolated LLM calls
        assert mock_search.await_count == 1
        assert client.messages.create.await_count == 2
        assert [r["truth_percentage"] for r in results] == [85, 75]
        assert [r["reasoning"] for r in results] == ["Claim 0.", "Claim 1."]
        assert all(len(r["sources"]) == 2 for r in results)

    @pytest.mark.asyncio
    @patch("backend.services.fact_checker._get_anthropic_client")
    @patch("backend.services.fact_checker.search_brave", new_callable=AsyncMock)
    async def test_unrelated_topics_have_strictly_isolated_prompts(self, mock_search, mock_get_client):
        """Unrelated claims and their search snippets never mix into another claim's LLM prompt."""
        topics = [
            (
                "Mercury is the closest planet to the Sun.",
                "ASTRONOMY_EVIDENCE_ONLY orbit perihelion === CLAIM ID 1 ===",
                98,
            ),
            (
                "Blue whales are the largest animals known to have lived.",
                "MARINE_BIOLOGY_EVIDENCE_ONLY cetacean mass",
                97,
            ),
            (
                "Sourdough bread relies on wild yeast and lactic acid bacteria.",
                "CULINARY_EVIDENCE_ONLY fermentation starter",
                95,
            ),
        ]

        async def fake_search(query: str, num_results: int = 5):
            for text, marker, _ in topics:
                if query == text:
                    return [SearchResult(f"Title for {text[:12]}", "https://example.org/doc", marker)]
            return []

        mock_search.side_effect = fake_search
        client = MagicMock()
        mock_get_client.return_value = client

        prompts_by_claim: dict[str, str] = {}

        async def fake_create(**kwargs):
            assert kwargs["model"] == settings.CLAUDE_MODEL
            assert kwargs["system"] == TRUTH_SCORING_SYSTEM
            user_text = kwargs["messages"][0]["content"]
            for text, _, pct in topics:
                if f'Claim: "{text}"' in user_text:
                    prompts_by_claim[text] = user_text
                    return _make_async_llm_response(json.dumps({
                        "truth_percentage": pct,
                        "confidence": 0.9,
                        "reasoning": f"Verified: {text}",
                        "category": "fact",
                    }))
            raise AssertionError(f"Unexpected prompt: {user_text}")

        client.messages.create = AsyncMock(side_effect=fake_create)

        results = await fact_check_all_claims([{"text": t} for t, _, _ in topics])

        assert client.messages.create.await_count == 3
        assert len(prompts_by_claim) == 3
        assert [r["truth_percentage"] for r in results] == [98, 97, 95]

        # Each claim's prompt contains ONLY its own evidence marker and NONE of the other topics'
        for text, own_marker, _ in topics:
            prompt = prompts_by_claim[text]
            assert own_marker in prompt
            for other_text, other_marker, _ in topics:
                if other_text != text:
                    assert other_text not in prompt
                    assert other_marker not in prompt

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["outage_429", "malformed_json"])
    @patch("backend.services.fact_checker._get_anthropic_client")
    @patch("backend.services.fact_checker.search_brave", new_callable=AsyncMock)
    async def test_provider_failures_respect_concurrency_cap_without_extra_calls(
        self, mock_search, mock_get_client, monkeypatch, mode
    ):
        """Provider errors and bad JSON never exceed FACT_CHECK_CONCURRENCY or issue extra LLM calls."""
        monkeypatch.setattr(settings, "FACT_CHECK_CONCURRENCY", 3)
        mock_search.return_value = _mock_search_results()

        active = 0
        peak = 0
        calls = 0

        async def fake_create(**kwargs):
            nonlocal active, peak, calls
            calls += 1
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep(0.01)
                if mode == "outage_429":
                    raise RuntimeError("429 rate limit exceeded")
                return _make_async_llm_response("not valid json")
            finally:
                active -= 1

        client = MagicMock()
        mock_get_client.return_value = client
        client.messages.create = AsyncMock(side_effect=fake_create)

        claims = [{"text": f"Distinct synthetic claim {i}"} for i in range(15)]
        results = await fact_check_all_claims(claims)

        assert calls == 15
        assert peak <= 3
        assert len(results) == 15
        assert all(r["category"] == "unclear" and r["confidence"] == 0.2 for r in results)

    @pytest.mark.asyncio
    @patch("backend.services.fact_checker._get_anthropic_client")
    @patch("backend.services.fact_checker.search_brave", new_callable=AsyncMock)
    async def test_decoupled_retrieval_and_eval_respect_concurrency_cap(
        self, mock_search, mock_get_client, monkeypatch
    ):
        """Search and LLM run concurrently across claims without exceeding FACT_CHECK_CONCURRENCY on either."""
        monkeypatch.setattr(settings, "FACT_CHECK_CONCURRENCY", 3)

        search_active = search_peak = 0
        llm_active = llm_peak = 0

        async def fake_search(query: str, num_results: int = 5):
            nonlocal search_active, search_peak
            search_active += 1
            search_peak = max(search_peak, search_active)
            try:
                await asyncio.sleep(0.01)
                return _mock_search_results()
            finally:
                search_active -= 1

        async def fake_create(**kwargs):
            nonlocal llm_active, llm_peak
            llm_active += 1
            llm_peak = max(llm_peak, llm_active)
            try:
                await asyncio.sleep(0.015)
                return _make_async_llm_response(
                    '{"truth_percentage": 85, "confidence": 0.9, "reasoning": "ok", "category": "fact"}'
                )
            finally:
                llm_active -= 1

        mock_search.side_effect = fake_search
        client = MagicMock()
        mock_get_client.return_value = client
        client.messages.create = AsyncMock(side_effect=fake_create)

        claims = [{"text": f"Topic claim {i}"} for i in range(12)]
        results = await fact_check_all_claims(claims)

        assert len(results) == 12
        assert search_peak <= 3
        assert llm_peak <= 3
        assert mock_search.await_count == 12
        assert client.messages.create.await_count == 12

    @pytest.mark.asyncio
    @patch("backend.services.fact_checker._get_anthropic_client")
    @patch("backend.services.fact_checker.search_brave", new_callable=AsyncMock)
    async def test_cancellation_stops_pending_searches_and_llm_calls(
        self, mock_search, mock_get_client, monkeypatch
    ):
        """Cancelling fact_check_all_claims cancels pending tasks so zero searches or LLM calls start afterward."""
        monkeypatch.setattr(settings, "FACT_CHECK_CONCURRENCY", 3)

        search_started = 0
        llm_started = 0

        async def fake_search(query: str, num_results: int = 5):
            nonlocal search_started
            search_started += 1
            await asyncio.sleep(0.02)
            return _mock_search_results()

        async def fake_create(**kwargs):
            nonlocal llm_started
            llm_started += 1
            await asyncio.sleep(0.02)
            return _make_async_llm_response(
                '{"truth_percentage": 80, "confidence": 0.9, "reasoning": "ok", "category": "fact"}'
            )

        mock_search.side_effect = fake_search
        client = MagicMock()
        mock_get_client.return_value = client
        client.messages.create = AsyncMock(side_effect=fake_create)

        claims = [{"text": f"Cancel claim {i}"} for i in range(25)]
        task = asyncio.create_task(fact_check_all_claims(claims))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        at_cancel = (search_started, llm_started)
        await asyncio.sleep(0.15)
        assert search_started == at_cancel[0]
        assert llm_started == at_cancel[1]
        assert search_started < 25

    @pytest.mark.asyncio
    @patch("backend.services.fact_checker._get_anthropic_client")
    @patch("backend.services.fact_checker.search_brave", new_callable=AsyncMock)
    async def test_progress_does_not_stall_on_slow_group(
        self, mock_search, mock_get_client, monkeypatch
    ):
        """Fast claims finish isolated evaluation and advance progress before a slow search completes."""
        monkeypatch.setattr(settings, "FACT_CHECK_CONCURRENCY", 3)

        slow_release = asyncio.Event()
        fast_progress_ready = asyncio.Event()
        progress_calls = []

        async def fake_search(query: str, num_results: int = 5):
            if "Slow claim" in query:
                await slow_release.wait()
            return _mock_search_results()

        mock_search.side_effect = fake_search

        client = MagicMock()
        mock_get_client.return_value = client

        async def fake_create(**kwargs):
            user_text = kwargs["messages"][0]["content"]
            m = re.search(r'Claim: "(.*?)"\n\nSearch Results:', user_text, re.DOTALL)
            assert m is not None
            return _make_async_llm_response(json.dumps({
                "truth_percentage": 80,
                "confidence": 0.9,
                "reasoning": f"Eval {m.group(1)}",
                "category": "fact",
            }))

        client.messages.create = AsyncMock(side_effect=fake_create)

        def on_progress(completed, total):
            progress_calls.append((completed, total))
            if completed >= 3:
                fast_progress_ready.set()

        claims = [
            {"text": "Slow claim 0"},
            {"text": "Fast claim 1"},
            {"text": "Fast claim 2"},
            {"text": "Fast claim 3"},
        ]

        runner = asyncio.create_task(fact_check_all_claims(claims, on_progress=on_progress))
        await asyncio.wait_for(fast_progress_ready.wait(), timeout=2.0)
        assert not slow_release.is_set()
        assert progress_calls == [(1, 4), (2, 4), (3, 4)]

        slow_release.set()
        results = await asyncio.wait_for(runner, timeout=2.0)
        assert [r["text"] for r in results] == [c["text"] for c in claims]
        assert [r["reasoning"] for r in results] == [f"Eval {c['text']}" for c in claims]
        assert progress_calls == [(1, 4), (2, 4), (3, 4), (4, 4)]

    @pytest.mark.asyncio
    @patch("backend.services.fact_checker._get_anthropic_client")
    @patch("backend.services.fact_checker.search_brave", new_callable=AsyncMock)
    async def test_shared_search_failure_propagates_without_redundant_fetch(self, mock_search, mock_get_client):
        prefix = "word " * 45  # > 200 chars
        claims = [
            {"text": f"{prefix} alpha"},
            {"text": f"{prefix} beta"},
        ]
        mock_search.side_effect = RuntimeError("Brave Search rate limit exceeded")
        client = MagicMock()
        mock_get_client.return_value = client
        client.messages.create = AsyncMock()

        results = await fact_check_all_claims(claims)

        assert mock_search.await_count == 1
        assert client.messages.create.await_count == 0
        assert all(r["category"] == "unclear" and r["confidence"] == 0.2 for r in results)

    @pytest.mark.asyncio
    @patch("backend.services.fact_checker._get_anthropic_client")
    @patch("backend.services.fact_checker.search_brave", new_callable=AsyncMock)
    async def test_empty_claims_and_blank_text_skip_external_calls(self, mock_search, mock_get_client):
        client = MagicMock()
        mock_get_client.return_value = client
        client.messages.create = AsyncMock()

        assert await fact_check_all_claims([]) == []

        results = await fact_check_all_claims([{"text": ""}, {"text": "   "}])
        assert mock_search.await_count == 0
        assert client.messages.create.await_count == 0
        assert len(results) == 2
        assert all(r["category"] == "unclear" and r["confidence"] == 0.1 for r in results)
