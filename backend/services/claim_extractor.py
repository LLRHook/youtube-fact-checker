"""LLM-based claim extraction from transcript text."""

import logging
import math
import anthropic
from backend.config import settings
from backend.utils.json_parser import parse_llm_json

logger = logging.getLogger(__name__)

_SENTENCE_ENDINGS = (".", "!", "?")
_DEFAULT_SEGMENT_WINDOW_SECONDS = 10.0
_DEFAULT_SEGMENT_GAP_SECONDS = 2.5
_DEFAULT_SEGMENT_MAX_CHARS = 240

_anthropic_client: anthropic.Anthropic | None = None


def _get_anthropic_client() -> anthropic.Anthropic:
    global _anthropic_client
    if _anthropic_client is None:
        _anthropic_client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)
    return _anthropic_client


def close_anthropic_client():
    """Close the shared sync Anthropic client. Call on app shutdown."""
    global _anthropic_client
    if _anthropic_client is not None:
        _anthropic_client.close()
        _anthropic_client = None


CLAIM_EXTRACTION_SYSTEM = """You are a fact-checking assistant analyzing a YouTube video transcript.

Your task: Extract ONLY explicit factual claims the content creator makes.

EXCLUDE:
- Greetings, salutations, pleasantries ("hey guys", "welcome back")
- Pure opinions or subjective statements ("I think", "In my opinion", "I love")
- Questions the creator asks
- Music or background audio markers ([Music], [Applause])
- Quotes explicitly attributed to others (unless the creator endorses the claim)
- Vague statements without specific, verifiable assertions
- Self-referential statements ("I uploaded a video last week")
- Calls to action ("subscribe", "like this video")

INCLUDE:
- Specific factual assertions (dates, numbers, statistics, scientific claims)
- Verifiable statements about events, people, places, history
- Claims about how things work (science, technology, health, etc.)
- Attributions of actions or statements to public figures or organizations

For each claim, provide:
1. "text" - The exact factual claim (clean it up for clarity but preserve meaning)
2. "timestamp_seconds" - The timestamp in seconds where the claim STARTS. Use the exact [MM:SS] timestamp shown before the line containing the claim. Convert MM:SS to seconds (e.g., [02:15] = 135). Do NOT estimate or approximate — use the timestamp from the transcript.
3. "category" - One of: "fact", "opinion", or "unclear"

Return ONLY a JSON array. If no factual claims found, return an empty array [].
Example: [{"text": "The Great Wall of China is visible from space", "timestamp_seconds": 45, "category": "fact"}]"""


def _safe_nonneg_float(value, default: float = 0.0, cap: float = 86400.0) -> float:
    """Coerce a numeric value to a finite non-negative float with upper cap."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    val = float(value)
    if not math.isfinite(val) or val < 0:
        return default
    return min(val, cap)


def format_timestamped_transcript(
    segments: list,
    *,
    max_window_seconds: float = _DEFAULT_SEGMENT_WINDOW_SECONDS,
    max_gap_seconds: float = _DEFAULT_SEGMENT_GAP_SECONDS,
    max_chars: int = _DEFAULT_SEGMENT_MAX_CHARS,
) -> str:
    """Compact adjacent short caption cues into timestamped utterance lines.

    Reduces repetitive [MM:SS] prefix bloat and mid-sentence breaks from raw
    auto-captions while preserving the start timestamp of every utterance.
    """
    lines: list[str] = []
    group_start: float | None = None
    group_last_end: float = 0.0
    group_parts: list[str] = []
    group_len = 0
    prev_normalized = ""

    def flush():
        nonlocal group_start, group_parts, group_len
        if group_parts and group_start is not None:
            mins = int(group_start // 60)
            secs = int(group_start % 60)
            lines.append(f"[{mins:02d}:{secs:02d}] {' '.join(group_parts)}")
        group_start = None
        group_parts = []
        group_len = 0

    for seg in segments:
        raw_text = getattr(seg, "text", "")
        text = " ".join(str(raw_text).split())
        if not text:
            continue

        normalized = text.casefold()
        if normalized == prev_normalized:
            continue
        prev_normalized = normalized

        start = _safe_nonneg_float(getattr(seg, "start", 0.0))
        duration = _safe_nonneg_float(getattr(seg, "duration", 0.0))
        end = start + duration

        if group_start is not None:
            prev_text = group_parts[-1]
            span = start - group_start
            gap = start - group_last_end
            projected_len = group_len + 1 + len(text)
            if (
                prev_text.endswith(_SENTENCE_ENDINGS)
                or span < 0
                or span > max_window_seconds
                or gap > max_gap_seconds
                or projected_len > max_chars
            ):
                flush()

        if group_start is None:
            group_start = start
            group_parts = [text]
            group_len = len(text)
        else:
            group_parts.append(text)
            group_len += 1 + len(text)
        group_last_end = max(end, start)

    flush()
    return "\n".join(lines)


def extract_claims(transcript_text: str, segments: list = None, max_duration_seconds: float = 0) -> list[dict]:
    """
    Use Claude to extract factual claims from a transcript.

    Args:
        transcript_text: Full transcript text
        segments: Optional list of TranscriptSegment objects for timestamp context
        max_duration_seconds: Video duration for timestamp clamping (0 = no clamping)

    Returns:
        List of claim dicts with text, timestamp_seconds, category
    """
    if not settings.ANTHROPIC_API_KEY:
        raise ValueError("ANTHROPIC_API_KEY not set. Add it to your .env file.")

    client = _get_anthropic_client()

    # Build compacted transcript with timestamps if segments available
    if segments:
        transcript_for_llm = format_timestamped_transcript(segments) or transcript_text
    else:
        transcript_for_llm = transcript_text

    user_prompt = f"""Analyze this YouTube video transcript and extract all factual claims.

TRANSCRIPT:
{transcript_for_llm}

Return ONLY a JSON array of claims. No other text."""

    response = client.messages.create(
        model=settings.CLAUDE_MODEL,
        max_tokens=4096,
        system=CLAIM_EXTRACTION_SYSTEM,
        messages=[{"role": "user", "content": user_prompt}],
    )

    if not response.content or not hasattr(response.content[0], 'text'):
        logger.warning("LLM returned empty content for claim extraction")
        return []
    response_text = response.content[0].text.strip()
    claims = parse_llm_json(response_text)
    if claims is None:
        logger.warning("LLM returned unparseable JSON for claim extraction (len=%d)", len(response_text))
        return []
    if isinstance(claims, dict):
        claims = claims.get("claims", [])
    if not isinstance(claims, list):
        logger.warning("LLM returned unexpected type for claims: %s", type(claims).__name__)
        return []

    # Validate and normalize
    valid_categories = ("fact", "opinion", "unclear")
    valid_claims = []
    dropped = 0
    for claim in claims:
        if not isinstance(claim, dict) or not isinstance(claim.get("text"), str):
            dropped += 1
            continue
        category = claim.get("category", "fact")
        if category not in valid_categories:
            category = "fact"
        try:
            ts = min(86400.0, max(0.0, float(claim.get("timestamp_seconds", 0))))
            if max_duration_seconds > 0 and ts > max_duration_seconds:
                logger.warning(
                    "Claim timestamp %.0f exceeds video duration %.0f, clamping: '%.50s'",
                    ts, max_duration_seconds, claim.get("text", ""),
                )
                ts = max_duration_seconds
        except (TypeError, ValueError):
            logger.warning("Invalid timestamp for claim: %.50s", claim.get("text", ""))
            ts = 0.0
        text = claim["text"].strip()
        if len(text) > 500:
            truncated = text[:500]
            last_space = truncated.rfind(' ')
            if last_space > 400:
                text = truncated[:last_space] + "…"
            else:
                text = truncated + "…"
            logger.info("Truncated claim from %d to %d chars", len(claim["text"]), len(text))
        if not text:
            dropped += 1
            continue
        valid_claims.append({
            "text": text,
            "timestamp_seconds": ts,
            "category": category,
        })

    if dropped:
        logger.warning("Dropped %d/%d invalid items from LLM claim extraction", dropped, len(claims))

    # Cap at max claims
    return valid_claims[: settings.MAX_CLAIMS_PER_VIDEO]
