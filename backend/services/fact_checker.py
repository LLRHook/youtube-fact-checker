"""Fact-checking service: combines web search + LLM truth scoring."""

import asyncio
import logging
import math
import anthropic
from backend.config import settings
from backend.services.search_service import search_brave, format_search_results
from backend.utils.json_parser import parse_llm_json

logger = logging.getLogger(__name__)

_anthropic_client: anthropic.AsyncAnthropic | None = None


def _get_anthropic_client() -> anthropic.AsyncAnthropic:
    global _anthropic_client
    if _anthropic_client is None:
        _anthropic_client = anthropic.AsyncAnthropic(api_key=settings.ANTHROPIC_API_KEY)
    return _anthropic_client


async def close_anthropic_client():
    """Close the shared async Anthropic client. Call on app shutdown."""
    global _anthropic_client
    if _anthropic_client is not None:
        await _anthropic_client.close()
        _anthropic_client = None


TRUTH_SCORING_SYSTEM = """You are a fact-checker. Evaluate the claim below against the provided search results.

Scoring guide:
- 90-100: Strong corroboration from multiple reliable sources
- 70-89: Generally supported with minor caveats
- 50-69: Mixed or partial evidence
- 30-49: Contradicted by some reliable sources
- 10-29: Strongly contradicted or debunked
- 0-9: Completely false according to all sources

If the claim is an opinion rather than a verifiable fact, set category to "opinion" and truth_percentage to 50.
If there isn't enough evidence to evaluate, set confidence lower (0.3-0.5) and truth_percentage to 50.

Return ONLY a JSON object (no markdown, no extra text):
{
  "truth_percentage": <0-100>,
  "confidence": <0.0-1.0>,
  "reasoning": "<2-3 sentence explanation of your assessment>",
  "category": "fact" or "opinion" or "unclear"
}"""

_QUOTE_CHARS = "\"'`\u201c\u201d\u2018\u2019"
_TRAILING_PUNCT = ".!?;:"


def _normalize_claim_key(claim_text: str) -> str:
    """Return a canonical grouping key for matching restated/duplicate claims."""
    text = " ".join((claim_text or "").split()).strip()
    while len(text) >= 2 and text[0] in _QUOTE_CHARS and text[-1] in _QUOTE_CHARS:
        text = text[1:-1].strip()
    text = text.rstrip(_TRAILING_PUNCT).strip()
    return text.casefold()


def _build_search_query(claim_text: str) -> str:
    """Build a bounded Brave Search query (trimmed at a word boundary)."""
    search_query = (claim_text or "").strip()
    if len(search_query) > 200:
        search_query = search_query[:200].rsplit(" ", 1)[0] or search_query[:200]
    return search_query


def _normalize_query_key(search_query: str) -> str:
    """Return a canonical key for coalescing identical search queries within a run."""
    return _normalize_claim_key(search_query)


def _clone_eval_result(result: dict) -> dict:
    """Return a copy of an evaluation result with cloned source dicts."""
    return {
        **result,
        "sources": [dict(s) for s in result.get("sources", [])],
    }


def _empty_claim_result() -> dict:
    return {
        "truth_percentage": 50,
        "confidence": 0.1,
        "reasoning": "Empty claim text — nothing to verify.",
        "sources": [],
        "category": "unclear",
    }


def _search_failure_result(exc: Exception) -> dict:
    return {
        "truth_percentage": 50,
        "confidence": 0.2,
        "reasoning": f"Could not verify: search failed ({str(exc)[:100]})",
        "sources": [],
        "category": "unclear",
    }


def _llm_failure_result(exc: Exception) -> dict:
    return {
        "truth_percentage": 50,
        "confidence": 0.2,
        "reasoning": f"Could not evaluate: LLM error ({str(exc)[:100]})",
        "sources": [],
        "category": "unclear",
    }


def _dedupe_safe_sources(search_results: list) -> list[dict]:
    """Deduplicate search results by URL and filter to http/https schemes."""
    seen_urls = set()
    sources = []
    for r in search_results:
        if r.url not in seen_urls and r.url.startswith(("https://", "http://")):
            seen_urls.add(r.url)
            sources.append({"title": r.title, "url": r.url, "snippet": r.snippet})
    return sources


def _normalize_eval_result(result: dict, search_results: list, claim_text: str) -> dict:
    """Validate, clamp, and attach deduplicated sources to a raw LLM evaluation dict."""
    sources = _dedupe_safe_sources(search_results)

    required_fields = ("truth_percentage", "confidence", "reasoning")
    missing = [f for f in required_fields if f not in result]
    if missing:
        logger.warning("LLM response missing fields %s for claim '%.50s'", missing, claim_text)

    category = result.get("category", "fact")
    if category not in ("fact", "opinion", "unclear"):
        category = "fact"

    try:
        truth_pct = float(result.get("truth_percentage", 50))
        if not math.isfinite(truth_pct):
            truth_pct = 50
        truth_pct = round(truth_pct)
    except (TypeError, ValueError):
        truth_pct = 50
    try:
        confidence = float(result.get("confidence", 0.5))
        if not math.isfinite(confidence):
            confidence = 0.5
    except (TypeError, ValueError):
        confidence = 0.5

    return {
        "truth_percentage": max(0, min(100, truth_pct)),
        "confidence": max(0.0, min(1.0, confidence)),
        "reasoning": (str(result.get("reasoning", "No reasoning provided.")).strip() or "No reasoning provided.")[:1000],
        "sources": sources,
        "category": category,
    }


async def _evaluate_claim_with_evidence(claim_text: str, search_results: list) -> dict:
    """Evaluate a single claim in isolation against only its own search results."""
    evidence_text = format_search_results(search_results)
    try:
        client = _get_anthropic_client()
        response = await client.messages.create(
            model=settings.CLAUDE_MODEL,
            max_tokens=1024,
            system=TRUTH_SCORING_SYSTEM,
            messages=[
                {
                    "role": "user",
                    "content": f'Claim: "{claim_text}"\n\nSearch Results:\n{evidence_text}\n\nEvaluate the truth of this claim.',
                }
            ],
        )

        if not response.content or not hasattr(response.content[0], "text"):
            raise ValueError("LLM returned empty content for fact-check evaluation")
        response_text = response.content[0].text.strip()
        result = parse_llm_json(response_text)
        if not isinstance(result, dict):
            raise ValueError("Failed to parse LLM JSON response")

    except Exception as e:
        logger.warning("LLM evaluation failed for claim '%.50s': %s", claim_text, e)
        return _llm_failure_result(e)

    return _normalize_eval_result(result, search_results, claim_text)


async def fact_check_claim(claim_text: str) -> dict:
    """
    Fact-check a single claim using web search + LLM evaluation.

    Args:
        claim_text: The factual claim to verify

    Returns:
        Dict with truth_percentage, confidence, reasoning, sources, category
    """
    claim_text = (claim_text or "").strip()
    if not claim_text:
        return _empty_claim_result()

    search_query = _build_search_query(claim_text)

    try:
        search_results = await search_brave(search_query, num_results=settings.SEARCH_RESULTS_PER_CLAIM)
    except Exception as e:
        logger.warning("Search failed for claim '%.50s': %s", claim_text, e)
        return _search_failure_result(e)

    return await _evaluate_claim_with_evidence(claim_text, search_results)


async def fact_check_all_claims(claims: list[dict], on_progress=None) -> list[dict]:
    """
    Fact-check all claims with canonical deduplication, singleflight search
    coalescing, independent retrieval/evaluation concurrency caps, and isolated
    per-claim LLM evaluation.

    Args:
        claims: List of claim dicts from claim_extractor
        on_progress: Optional callback(completed, total) for progress updates

    Returns:
        List of enriched claim dicts with truth scores (order preserved)
    """
    total = len(claims)
    if total == 0:
        return []

    results: list[dict | None] = [None] * total
    completed_count = 0
    lock = asyncio.Lock()

    async def record_group_result(member_indices: list[int], eval_result: dict):
        nonlocal completed_count
        async with lock:
            for idx in member_indices:
                results[idx] = {**claims[idx], **_clone_eval_result(eval_result)}
                completed_count += 1
                if on_progress:
                    on_progress(completed_count, total)

    # Step 1: Canonical claim grouping (deduplicate restated/equivalent claims)
    groups: list[dict] = []
    group_by_key: dict[str, int] = {}
    empty_indices: list[int] = []

    for i, claim in enumerate(claims):
        raw_text = (claim.get("text") or "").strip()
        key = _normalize_claim_key(raw_text)
        if not key:
            empty_indices.append(i)
            continue
        group_idx = group_by_key.get(key)
        if group_idx is None:
            group_idx = len(groups)
            group_by_key[key] = group_idx
            groups.append({"text": raw_text, "indices": [i]})
        else:
            groups[group_idx]["indices"].append(i)

    if empty_indices:
        await record_group_result(empty_indices, _empty_claim_result())

    if groups:
        # Step 2: Independent retrieval + singleflight query coalescing + isolated LLM eval.
        # Separate semaphores allow upcoming searches to overlap with ready LLM calls while
        # strictly enforcing FACT_CHECK_CONCURRENCY on each provider.
        search_semaphore = asyncio.Semaphore(settings.FACT_CHECK_CONCURRENCY)
        eval_semaphore = asyncio.Semaphore(settings.FACT_CHECK_CONCURRENCY)
        search_tasks: dict[str, asyncio.Task] = {}

        async def _bounded_search(query: str):
            async with search_semaphore:
                return await search_brave(query, num_results=settings.SEARCH_RESULTS_PER_CLAIM)

        async def process_group(group_idx: int, group: dict):
            search_query = _build_search_query(group["text"])
            query_key = _normalize_query_key(search_query)
            search_task = search_tasks.get(query_key)
            if search_task is None:
                search_task = asyncio.create_task(_bounded_search(search_query))
                search_tasks[query_key] = search_task

            try:
                search_results = await search_task
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning("Search failed for claim '%.50s': %s", group["text"], e)
                await record_group_result(group["indices"], _search_failure_result(e))
                return

            try:
                async with eval_semaphore:
                    eval_result = await _evaluate_claim_with_evidence(group["text"], search_results)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning("Unexpected error fact-checking claim group %d: %s", group_idx, e)
                eval_result = {
                    "truth_percentage": 50,
                    "confidence": 0.1,
                    "reasoning": "Fact-check failed due to an unexpected error.",
                    "sources": [],
                    "category": "unclear",
                }

            await record_group_result(group["indices"], eval_result)

        group_tasks = [asyncio.create_task(process_group(gi, g)) for gi, g in enumerate(groups)]
        try:
            await asyncio.gather(*group_tasks)
        finally:
            to_cancel = [t for t in (*group_tasks, *search_tasks.values()) if not t.done()]
            for t in to_cancel:
                t.cancel()
            if to_cancel:
                await asyncio.gather(*to_cancel, return_exceptions=True)

    # Pad any missing results with neutral fallback instead of silently dropping
    for i, r in enumerate(results):
        if r is None:
            logger.warning("Fact-check result %d was None, padding with fallback", i)
            results[i] = {
                **claims[i],
                "truth_percentage": 50,
                "confidence": 0.0,
                "reasoning": "Fact-check could not be completed.",
                "sources": [],
                "category": "unclear",
            }
    return results
