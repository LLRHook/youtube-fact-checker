"""Export stored claims from selected completed videos in a local SQLite database."""

import argparse
from collections import Counter
from contextlib import closing
import json
import math
from pathlib import Path
import re
import sqlite3
import sys
from urllib.parse import urlsplit


MAX_VIDEOS = 20
MAX_ROWS = 3000  # 20 videos × 30 claims × 5 links. Reject overflow, never split a claim.


def ledger_query(video_ids: list[str]) -> tuple[str, tuple]:
    if not 1 <= len(video_ids) <= MAX_VIDEOS:
        raise ValueError(f"Select 1 to {MAX_VIDEOS} video IDs.")
    if any(not re.fullmatch(r"[a-zA-Z0-9_-]{11}", vid) for vid in video_ids):
        raise ValueError("Use bare 11-character video IDs.")
    ids = sorted(set(video_ids))
    placeholders = ",".join("?" for _ in ids)
    query = f"""
        SELECT v.id AS video_id, v.title, v.channel, v.created_at AS video_created_at,
               c.id AS claim_id, c.claim_index, c.text, c.timestamp_seconds,
               c.created_at AS claim_created_at, c.category, c.confidence, c.truth_percentage,
               s.id AS source_id, s.title AS source_title, s.url
        FROM videos v
        LEFT JOIN claims c ON c.video_id = v.id
        LEFT JOIN claim_sources s ON s.claim_id = c.id
        WHERE v.status = 'completed' AND v.id IN ({placeholders})
        ORDER BY v.id, c.claim_index, c.id, s.id
        LIMIT ?
    """
    return query, (*ids, MAX_ROWS + 1)


def web_link(url: str | None) -> bool:
    if not url or "\\" in url or any(char.isspace() or not char.isprintable() for char in url):
        return False
    try:
        parts = urlsplit(url)
        return (parts.scheme in ("https", "http") and bool(parts.hostname)
                and parts.username is None and parts.port != 0)
    except ValueError:
        return False


def _number(value):
    # JSON cannot represent non-finite legacy readings. A missing assessment
    # must stay missing so that it cannot be mistaken for a zero.
    return value if isinstance(value, (int, float)) and math.isfinite(value) else None


def _flags(claim: dict) -> list[str]:
    flags = []
    if not (claim["text"] or "").strip():
        flags.append("missing_text")
    if claim["category"] == "unclear":
        flags.append("unclear")
    if not claim["category"] or claim["truth_percentage"] is None or claim["confidence"] is None:
        flags.append("incomplete_assessment")
    if claim["confidence"] is not None and claim["confidence"] <= 0.5:
        flags.append("low_confidence")
    if not claim["sources"]:
        flags.append("missing_source_links")
    return flags


def build_ledger(rows) -> dict:
    """Keep each claim's assessment and sources separate, even for exact repeats."""
    videos = {}
    claims = {}
    for index, row in enumerate(rows):
        if index >= MAX_ROWS:
            raise ValueError("Too many stored rows. Select fewer videos.")
        vid = row["video_id"]
        if vid not in videos:
            videos[vid] = {
                "video_id": vid, "title": row["title"], "channel": row["channel"],
                "video_created_at": row["video_created_at"] or None, "claim_count": 0,
            }
        cid = row["claim_id"]
        if cid is None:
            continue
        if cid not in claims:
            videos[vid]["claim_count"] += 1
            claims[cid] = {
                "video_id": vid, "claim_index": row["claim_index"], "text": row["text"],
                "timestamp_seconds": _number(row["timestamp_seconds"]),
                "claim_created_at": row["claim_created_at"] or None,
                "category": row["category"], "confidence": _number(row["confidence"]),
                "truth_percentage": _number(row["truth_percentage"]), "sources": [], "omitted_links": 0,
            }
        if row["source_id"] is not None:
            if web_link(row["url"]):
                claims[cid]["sources"].append({"title": row["source_title"], "url": row["url"]})
            else:
                claims[cid]["omitted_links"] += 1

    groups = {}
    for cid, claim in claims.items():
        claim["flags"] = _flags(claim)
        # Preserve punctuation, quantities and negation. Never match two missing texts.
        key = " ".join((claim["text"] or "").split()).casefold()
        groups.setdefault(key or cid, []).append(claim)

    comparisons = []
    for occurrences in groups.values():
        links = Counter()
        for claim in occurrences:
            links.update({source["url"] for source in claim["sources"]})
        comparisons.append({
            "occurrence_count": len(occurrences),
            "video_count": len({claim["video_id"] for claim in occurrences}),
            "repeated_source_urls": sorted(url for url, count in links.items() if count > 1),
            "occurrences": occurrences,
        })
    return {
        "note": "Stored assessments only. Repeated text or links do not establish independent corroboration.",
        "videos": list(videos.values()),
        "groups": comparisons,
    }


def export_ledger(database: Path, video_ids: list[str]) -> dict:
    query, params = ledger_query(video_ids)
    uri = database.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        return build_ledger(conn.execute(query, params))


def comparison_page(ledger: dict) -> str:
    """Bundle the same reader used by /compare without any remote assets."""
    root = Path(__file__).resolve().parents[1] / "frontend"
    html = (root / "compare.html").read_text(encoding="utf-8")
    css = (root / "compare.css").read_text(encoding="utf-8")
    js = (root / "compare.js").read_text(encoding="utf-8")
    data = json.dumps(ledger, separators=(",", ":"), allow_nan=False).replace("<", r"\u003c")
    return (
        html.replace('<link rel="stylesheet" href="/compare.css">', f"<style>{css}</style>")
        .replace('<script src="/compare.js"></script>', f"<script>{js}</script>")
        .replace('<!--OFFLINE-->', '<meta http-equiv="Content-Security-Policy" '
                 'content="default-src \'none\'; style-src \'unsafe-inline\'; script-src \'unsafe-inline\'">')
        .replace('<!--SAVED_RESULTS-->', data)
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--html", type=Path, help="Export a new, self-contained comparison page")
    parser.add_argument("database", type=Path, help="Existing SQLite file to open read-only")
    parser.add_argument("video_ids", nargs="+", help=f"1 to {MAX_VIDEOS} bare video IDs")
    args = parser.parse_args()
    try:
        ledger = export_ledger(args.database, args.video_ids)
        if args.html:
            result = comparison_page(ledger)
            with args.html.open("x", encoding="utf-8") as destination:
                destination.write(result)
            return
        output = json.dumps(ledger, indent=2, ensure_ascii=False, allow_nan=False)
        sys.stdout.buffer.write((output + "\n").encode("utf-8"))
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
