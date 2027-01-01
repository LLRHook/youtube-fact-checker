# YouTube Fact Checker

Review extracted claims, their saved assessments and the sources cited for each one.
Paste a YouTube link for a new analysis or [open a read-only archive](docs/hosting.md#serve-an-existing-archive) without provider keys.

See [Hosting without Railway](docs/hosting.md) for Render Free deployment,
durable Postgres storage, and importing an existing SQLite database.

## Quick Start

### 1. Install dependencies

Use Python 3.11 or later. CI runs on 3.12. The test tools have a separate
`requirements-dev.txt` file.

```bash
pip install -r requirements.txt
```

### 2. Set up API keys

Copy `.env.example` to `.env` and add your keys:

```bash
cp .env.example .env
```

You need:
- **Anthropic API key** — [console.anthropic.com](https://console.anthropic.com)
- **Brave Search API key** — [api.search.brave.com](https://api.search.brave.com)

### 3. Run the app

```bash
python -m backend.main
```

Open [http://localhost:8000](http://localhost:8000) in your browser.

## Compare stored claims offline

From the project root, pass an existing local SQLite file and 1–20 bare video IDs.
The example uses fictional IDs. Replace them with IDs from your completed analyses.

```bash
python -m scripts.claim_ledger data/factchecker.db -- fable000001 fable000002
```

The command prints UTF-8 JSON to standard output. It uses Python's standard library,
opens the database read-only and never loads app settings, calls providers or opens
links. One scoped query reads only completed videos in the selection, including
those with zero claims. Missing and unfinished videos are omitted. Duplicate IDs
count once. If the join exceeds 3,000 rows, select fewer videos to keep sources intact.

Each group compares the full stored claim text after case folding and collapsing
whitespace. Punctuation, numbers and negation still matter. Each occurrence keeps
its exact text, video ID, timestamp, stored assessment and own source links.
`repeated_source_urls` lists identical URLs found on multiple occurrences in that
group. Repetition does not establish independent corroboration.

When reading the export, check `flags` for unclear assessments, confidence at
or below 0.5, missing text, incomplete scores or missing source links.
`omitted_links` counts source rows without a usable HTTP(S) link. Creation dates
refer to the stored video and claim records. Missing dates stay null. The database
doesn't record source publication dates.

## How It Works

1. You paste a YouTube URL (videos under 10 minutes)
2. The app extracts the video's transcript using YouTube captions, removes consecutive duplicate auto-caption cues, and compacts short fragments into `[MM:SS]` utterance windows
3. Claude (Haiku) identifies factual claims from the compacted transcript
4. Canonical duplicate claims are grouped and identical search queries are coalesced in-flight before querying Brave Search (5 results per unique query)
5. Each unique claim is evaluated independently in its own isolated Claude Haiku request against only its own search results, with retrieval and evaluation running under separate bounded concurrency caps so slow searches do not stall other claims
6. Results are displayed with an overall accuracy score

## Configuration & Rate Limits

Optional environment variables (defaults in `backend/config.py`):

- **`FACT_CHECK_CONCURRENCY`** (default `3`, range `1`–`10`): maximum concurrent Brave Search requests and maximum concurrent isolated Claude Haiku evaluations. Individual search or LLM failures return a neutral low-confidence `"unclear"` fallback without triggering extra retry fan-out; cancelling an in-flight run cancels unfinished search and evaluation tasks.
- **`IP_DAILY_LIMIT`** (default `3`, range `1`–`100`): max non-failed videos per client IP per UTC day (`429` when exceeded).
- **`DAILY_VIDEO_LIMIT`** (default `20`, range `1`–`1000`): site-wide daily immediate-processing cap; additional requests are queued and drained every **`QUEUE_INTERVAL_MINUTES`** (default `60`, range `1`–`1440`).

## Tech Stack

- **Backend**: Python / FastAPI
- **LLM**: Anthropic Claude Haiku (`claude-haiku-4-5-20251001`)
- **Search**: Brave Search API
- **Frontend**: Vanilla HTML/CSS/JS
- **Transcript**: youtube-transcript-api

## Limitations

- Only works with videos that have captions (auto-generated or manual)
- **Timestamp compaction tradeoff:** Adjacent short auto-caption cues are merged into utterance lines (up to 10s / 240 chars, split on sentence endings or >2.5s pauses) to cut prompt bloat; on unpunctuated auto-captions, a mid-window claim may snap to the start of its <=10s window
- Speaker identification is approximate (uses LLM filtering, not audio diarization)
- Truth scores are AI estimates, not definitive verdicts
- Rate-limited by application caps (`IP_DAILY_LIMIT`, `DAILY_VIDEO_LIMIT`) and external API quotas
