from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

import app.main as main_module
from app.main import app
from app.schemas import QARequest, QAResponse


client = TestClient(app)


def test_health_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_MODE", "mock")

    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "mode": "mock"}

def _set_client_state(
    monkeypatch: pytest.MonkeyPatch,
    *,
    mode: str,
    api_key: str | None,
) -> None:
    if hasattr(main_module, "llm_client"):
        client = main_module.llm_client
        monkeypatch.setattr(client, "mode", mode)
        monkeypatch.setattr(client, "api_key", api_key)
        monkeypatch.setattr(client, "_genai_client", None)
    elif hasattr(main_module, "get_llm_client"):
        base_client = main_module.get_llm_client()
        monkeypatch.setattr(base_client, "mode", mode)
        monkeypatch.setattr(base_client, "api_key", api_key)
        monkeypatch.setattr(base_client, "_genai_client", None)
    else:
        pytest.skip("app.main does not expose a patchable llm_client attribute")

def test_qa_endpoint_happy_path_matches_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_MODE", "mock")
    _set_client_state(monkeypatch, mode="mock", api_key=None)
    monkeypatch.setattr(main_module.llm_client, "mode", "mock")

    response = client.post(
        "/v1/qa",
        json={
            "question": "How are API responses validated?",
            "context_chunks": ["Pydantic validates server payloads."],
            "prompt_version": "qa_v1",
        },
    )

    assert response.status_code == 200
    parsed = QAResponse.model_validate(response.json())
    assert parsed.status == "answered"
    assert len(parsed.citations) >= 1
    assert parsed.prompt_version == "qa_v1"
    assert parsed.latency_ms >= 0


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"question": "", "prompt_version": "qa_v1"},
        {"question": "   ", "prompt_version": "qa_v1"},
        {"question": "x" * 2500, "prompt_version": "qa_v1"},
        {"question": "Valid question?", "context_chunks": ["chunk"] * 25},
    ],
)
def test_qa_endpoint_rejects_invalid_request_with_422(bad_payload: dict) -> None:
    response = client.post("/v1/qa", json=bad_payload)
    assert response.status_code == 422


def test_qa_endpoint_live_mode_without_api_key_returns_502(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_MODE", "live")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    _set_client_state(monkeypatch, mode="live", api_key=None)
    monkeypatch.setattr(main_module.llm_client, "mode", "live")
    monkeypatch.setattr(main_module.llm_client, "api_key", None)
    monkeypatch.setattr(main_module.llm_client, "_genai_client", None)

    response = client.post(
        "/v1/qa",
        json={"question": "What is the SLA?", "prompt_version": "qa_v1"},
    )

    assert response.status_code == 502
    assert "GEMINI_API_KEY" in response.json()["detail"]


def test_qa_request_strips_whitespace() -> None:
    req = QARequest(question="  What is the latency budget?  ")
    assert req.question == "What is the latency budget?"


def test_qa_response_invariant_rejects_refusal_with_citations() -> None:
    with pytest.raises(ValidationError):
        QAResponse(
            status="refused",
            answer="Refused.",
            citations=[
                {
                    "source_id": "doc-1",
                    "title": "Doc",
                    "snippet": "Should not be here.",
                    "score": 0.5,
                }
            ],
            confidence=0.0,
            prompt_version="qa_v1",
            latency_ms=10,
        )