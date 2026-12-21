from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.main import app
from app.schemas import QARequest, QAResponse


client = TestClient(app)


def test_health_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_MODE", "mock")

    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "mode": "mock"}


def test_qa_endpoint_happy_path_matches_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_MODE", "mock")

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


def test_qa_endpoint_non_mock_mode_returns_501(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_MODE", "live")

    response = client.post(
        "/v1/qa",
        json={"question": "What is the SLA?", "prompt_version": "qa_v1"},
    )

    assert response.status_code == 501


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