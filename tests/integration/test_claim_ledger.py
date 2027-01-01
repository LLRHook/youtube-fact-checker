"""Offline ledger contracts against the app schema and the actual local CLI."""

import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from backend import database as db
from scripts import claim_ledger as ledger


FIRST = "fable000001"
SECOND = "fable000002"
SHARED = "https://archive.invalid/map"


async def seed(vid, claims, status="completed"):
    await db.create_video(vid, f"https://video.invalid/{vid}", status=status)
    await db.create_claims(vid, claims)
    async with db._db() as conn:
        await conn.execute(
            """UPDATE videos SET title = ?, channel = 'Kite maps', created_at = '2025-05-01',
               transcript_text = 'excluded transcript', ip_address = 'excluded address'
               WHERE id = ?""", (vid, vid),
        )
        await conn.execute(
            "UPDATE claims SET created_at = '2025-05-02' WHERE video_id = ?", (vid,),
        )
        await conn.commit()


async def read_ledger(ids):
    # Run the CLI's exact projection on either app adapter, including Postgres in CI.
    async with db._db() as conn:
        async with conn.execute(*ledger.ledger_query(ids)) as cursor:
            return ledger.build_ledger(await cursor.fetchall())


async def test_repeat_parity_and_source_attribution(client, init_test_db):
    original = "  Lúna\tBay has 2 moons. "
    repeat = "LÚNA Bay HAS  2 moons."
    await seed(FIRST, [
        {"text": original, "timestamp_seconds": 9.5, "confidence": 0.9, "truth_percentage": 84,
         "sources": [{"title": "Map", "url": SHARED, "snippet": "excluded snippet"},
                     {"title": "Atlas", "url": "https://atlas.invalid/a"}]},
        {"text": repeat, "timestamp_seconds": 13, "category": "unclear", "confidence": 0.2},
        {"text": "Lúna Bay has 3 moons."},
    ])
    await seed(SECOND, [
        {"text": repeat, "timestamp_seconds": 30, "confidence": 0.4, "truth_percentage": 21,
         "sources": [{"title": "Old map", "url": SHARED}]},
        {"text": "Lúna Bay has 2 moons?", "category": "opinion"},
        {"text": "Lúna Bay does not have 2 moons."},
    ])
    report = await read_ledger([SECOND, FIRST, FIRST])
    assert report == await read_ledger([FIRST, SECOND])
    assert "independent corroboration" in report["note"]
    assert [group["occurrence_count"] for group in report["groups"]] == [3, 1, 1, 1]
    group = report["groups"][0]
    assert group["video_count"] == 2
    assert group["repeated_source_urls"] == [SHARED]
    a, b, c = group["occurrences"]
    assert [a["text"], b["text"], c["text"]] == [original, repeat, repeat]
    assert a["flags"] == []
    assert b["flags"] == ["unclear", "low_confidence", "missing_source_links"]
    assert b["sources"] == []
    assert c["flags"] == ["low_confidence"]
    assert "excluded" not in json.dumps(report)

    for video in report["videos"]:
        vid = video["video_id"]
        detail = (await client.get(f"/api/videos/{vid}")).json()
        assert video["video_created_at"] == detail["created_at"] == "2025-05-01"
        assert video["title"] == detail["title"]
        assert video["channel"] == detail["channel"]
        claims = [item for g in report["groups"] for item in g["occurrences"] if item["video_id"] == vid]
        assert video["claim_count"] == len(claims) == len(detail["claims"]) == 3
        for item in claims:
            prior = detail["claims"][item["claim_index"] - 1]
            assert item["claim_created_at"] == "2025-05-02"
            for key in ("text", "timestamp_seconds", "category", "confidence", "truth_percentage"):
                assert item[key] == prior[key]
            assert sorted((s["title"], s["url"]) for s in item["sources"]) == sorted(
                (s["title"], s["url"]) for s in prior["sources"]
            )
    if not db._DATABASE_URL:
        assert ledger.export_ledger(Path(init_test_db), [SECOND, FIRST]) == report


async def test_completed_only_and_missing_values(init_test_db):
    await seed(FIRST, [
        {"text": None, "confidence": None, "truth_percentage": None, "category": None,
         "sources": [{"url": ""}, {"url": "file:///missing"}, {"url": "https://"}]},
        {"text": " ", "sources": [{"url": SHARED}, {"url": SHARED}, {"url": None}]},
    ])
    await seed(SECOND, [])
    async with db._db() as conn:
        await conn.execute("UPDATE videos SET created_at = NULL WHERE id = ?", (FIRST,))
        await conn.execute("UPDATE claims SET created_at = NULL WHERE video_id = ?", (FIRST,))
        await conn.commit()
    excluded = []
    for i, status in enumerate(["processing", "queued", "failed", "completed"]):
        vid = f"other{i:06d}"
        await seed(vid, [{"text": "Unselected", "sources": [{"url": "https://other.invalid"}]}], status)
        if status != "completed":
            excluded.append(vid)
    unavailable = [*excluded, "absent00000"]
    report = await read_ledger([FIRST, SECOND, *unavailable])
    assert report == await read_ledger([FIRST, SECOND])
    assert [v["claim_count"] for v in report["videos"]] == [2, 0]
    assert report["videos"][0]["video_created_at"] is None
    first, second = report["groups"]
    missing = first["occurrences"][0]
    assert missing["flags"] == ["missing_text", "incomplete_assessment", "missing_source_links"]
    assert missing["omitted_links"] == 3 and not missing["sources"]
    assert missing["claim_created_at"] is missing["truth_percentage"] is missing["confidence"] is None
    assert second["repeated_source_urls"] == []
    assert second["occurrences"][0]["omitted_links"] == 1
    empty = await read_ledger(unavailable)
    assert empty["videos"] == empty["groups"] == []


async def test_one_scoped_query_at_both_limits(init_test_db, capture_db_queries):
    ids = [f"scope{i:06d}" for i in range(ledger.MAX_VIDEOS)]
    for vid in ids:
        await seed(vid, [{"text": f"Kite {i}", "sources": [
            {"url": SHARED}, {"url": f"https://kite.invalid/{vid}/{i}"},
        ]} for i in range(3)])
    for n in (1, ledger.MAX_VIDEOS):
        capture_db_queries.reset()
        report = await read_ledger(ids[:n])
        assert len(report["videos"]) == n
        assert [g["occurrence_count"] for g in report["groups"]] == [n] * 3
        assert capture_db_queries.rows_fetched == n * 3 * 2
        query, = capture_db_queries.queries
        sql = query.lower()
        assert sql.startswith("select ") and "v.id in (" in sql and "limit ?" in sql
        assert all(s not in sql for s in (
            "*", "transcript", "ip_address", "snippet", "reasoning", "error", "summary", ids[0],
        ))


@pytest.mark.parametrize("ids", [[], [FIRST] * 21, ["short"], ["*"], [FIRST + "\n"], [FIRST, ""]])
def test_reject_unbounded_or_invalid_selection(ids):
    with pytest.raises(ValueError):
        ledger.ledger_query(ids)


async def test_overflow_does_not_return_partial_evidence(init_test_db, monkeypatch):
    await seed(FIRST, [{"text": "Two maps", "sources": [{"url": SHARED}, {"url": SHARED}]}])
    monkeypatch.setattr(ledger, "MAX_ROWS", 1)
    with pytest.raises(ValueError, match="fewer videos"):
        await read_ledger([FIRST])


async def test_local_command_read_only_and_dependency_free(init_test_db, monkeypatch):
    if db._DATABASE_URL:
        pytest.skip("SQLite file entry point only")
    await seed(FIRST, [{"text": "Lúna Bay", "sources": [{"url": SHARED}]}])
    path = Path(init_test_db)
    before = path.read_bytes()
    statements = []
    connect = sqlite3.connect

    def trace(database, **kwargs):
        assert database == path.resolve().as_uri() + "?mode=ro"
        conn = connect(database, **kwargs)
        conn.set_trace_callback(statements.append)
        return conn

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", trace)
        expected = ledger.export_ledger(path, [FIRST])
    assert len(statements) == 1 and statements[0].strip().startswith("SELECT")
    cmd = [sys.executable, "-B", "-S", "-m", "scripts.claim_ledger"]
    run = subprocess.run([*cmd, str(path), "--", FIRST], check=True, capture_output=True, encoding="utf-8")
    assert "Lúna Bay" in run.stdout
    assert json.loads(run.stdout) == expected
    assert path.read_bytes() == before
    missing = path.with_name("absent.db")
    run = subprocess.run([*cmd, str(missing), FIRST], capture_output=True, text=True)
    assert run.returncode != 0 and not run.stdout and not missing.exists()


async def test_web_comparison_matches_cli_and_respects_limits(client, capture_db_queries, monkeypatch):
    await seed(FIRST, [{"text": "Harbour", "sources": [{"title": "Map", "url": SHARED}]}])
    await seed(SECOND, [{"text": "HARBOUR", "sources": [{"title": "Old map", "url": SHARED}]}])
    await seed("later000001", [{"text": "excluded draft"}], status="queued")
    ids = [FIRST, SECOND, SECOND, "later000001"]
    expected = await read_ledger(ids)
    capture_db_queries.reset()
    r = await client.get("/api/compare", params={"video": ids})
    assert r.status_code == 200 and r.json() == expected
    assert r.headers["cache-control"] == "no-store"
    assert len(capture_db_queries.queries) == 1 and capture_db_queries.rows_fetched == 2
    assert "excluded" not in r.text and "snippet" not in r.text
    capture_db_queries.reset()
    for params in ({},{"video":"bad"},{"video":[FIRST]*21}):
        assert (await client.get("/api/compare",params=params)).status_code == 422
    assert capture_db_queries.queries == []
    monkeypatch.setattr(ledger,"MAX_ROWS",1)
    r = await client.get("/api/compare",params={"video":ids})
    assert r.status_code == 422 and "fewer videos" in r.text and "groups" not in r.text


async def test_unknown_values_stay_unknown_in_detail_and_comparison(client, capture_db_queries):
    await seed(FIRST, [{"text":None,"confidence":None,"truth_percentage":None,"category":None,
                        "sources":[{"title":"no address","url":None}]}])
    capture_db_queries.reset()
    r = await client.get("/api/videos/"+FIRST)
    assert r.status_code==200
    [claim] = r.json()["claims"]
    assert claim["confidence"] is None and claim["truth_percentage"] is None
    assert not claim["sources"] and claim["category"]=="unclear"
    assert (await client.get("/video/"+FIRST)).status_code==200
    queries=[q.lower() for q in capture_db_queries.queries if "from videos" in q.lower()]
    assert len(queries)==2 and all(
        not any(field in query for field in ("select *", "transcript_text", "ip_address"))
        for query in queries
    )
    r=await client.get("/api/compare",params={"video":FIRST})
    [item]=r.json()["groups"][0]["occurrences"]
    assert item["omitted_links"]==1 and "missing_text" in item["flags"]


async def test_reader_static_assets_and_compression(client):
    assert "Compare claims" in (await client.get("/compare")).text
    for path in ("/compare.css","/compare.js","/pick.css"):
        small=await client.get(path,headers={"Accept-Encoding":"gzip"})
        raw=await client.get(path,headers={"Accept-Encoding":"identity"})
        assert small.headers.get("content-encoding")=="gzip"
        assert len(small.content)>small.num_bytes_downloaded and small.content==raw.content


async def test_standalone_reader_is_literal_and_never_overwrites(init_test_db,tmp_path):
    if db._DATABASE_URL:
        pytest.skip("SQLite file entry point only")
    await seed(FIRST,[{"text":"Map </script> & <b>Bay</b>","sources":[{"url":SHARED}]}])
    output=tmp_path/"map.html"
    cmd=[sys.executable,"-B","-S","-m","scripts.claim_ledger","--html",str(output),init_test_db,"--",FIRST]
    subprocess.run(cmd,check=True,capture_output=True)
    html=output.read_text(encoding="utf-8")
    assert "<!--SAVED_RESULTS-->" not in html and r"\u003c/script>" in html
    assert 'src="/compare.js"' not in html and 'href="/compare.css"' not in html
    assert 'content="default-src' in html and "excluded" not in html
    assert subprocess.run(cmd,capture_output=True).returncode!=0
    assert output.read_text(encoding="utf-8")==html
