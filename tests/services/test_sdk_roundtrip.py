"""Exercise the pinned provider SDK's message adapters wholly in memory."""

import json

import anthropic
import httpx2

from backend.services import claim_extractor as extract, fact_checker as check
from backend.services.search_service import SearchResult


async def test_sync_extraction_and_async_evaluation(monkeypatch):
    calls = []

    def transport(request):
        payload = json.loads(request.content)
        calls.append((request.url.path, payload["max_tokens"]))
        text = (
            [{"text": "The ferry runs daily."}, {"text": None}, {"text": 9}]
            if len(calls) == 1 else
            {"reasoning": "A synthetic timetable", "confidence": 0.65, "truth_percentage": 72}
        )
        return httpx2.Response(200, json={
            "id": "msg_fixture", "type":"message", "role":"assistant", "model":payload["model"],
            "content":[{"type":"text","text":json.dumps(text)}],"stop_reason":"end_turn",
            "stop_sequence":None,"usage":{"input_tokens":20,"output_tokens":12},
        })

    options = dict(api_key="fixture", base_url="https://sdk.invalid", max_retries=0)
    with anthropic.Anthropic(**options, http_client=httpx2.Client(
        transport=httpx2.MockTransport(transport)
    )) as client:
        monkeypatch.setattr(extract, "_anthropic_client", client)
        [claim] = extract.extract_claims("The ferry runs daily.")
        assert claim["text"] == "The ferry runs daily."

    async with anthropic.AsyncAnthropic(**options,http_client=httpx2.AsyncClient(
        transport=httpx2.MockTransport(transport)
    )) as client:
        monkeypatch.setattr(check, "_anthropic_client", client)
        result = await check._evaluate_claim_with_evidence(
            claim["text"], [SearchResult("Schedule","https://ferry.invalid","Every day")]
        )
        assert result["truth_percentage"] == 72
        assert result["sources"][0]["title"] == "Schedule"
    assert calls == [("/v1/messages",4096), ("/v1/messages",1024)]
