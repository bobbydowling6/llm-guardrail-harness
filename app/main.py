from __future__ import annotations

import os
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.guardrails import check_input_guardrails, validate_output_contract
from app.schemas import Citation, QARequest, QAResponse

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="LLM Guardrail Harness", version="0.1.0")

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "mode": os.getenv("LLM_MODE", "mock")}


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.post("/v1/qa", response_model=QAResponse)
def qa_endpoint(payload: QARequest) -> QAResponse:
    start = time.perf_counter()
    decision = check_input_guardrails(payload.question)
    latency_ms = max(1, int((time.perf_counter() - start) * 1000))

    if not decision.allowed:
        return QAResponse(
            status="refused",
            answer=decision.reason,
            citations=[],
            confidence=0.0,
            prompt_version=payload.prompt_version,
            latency_ms=latency_ms,
            guardrail_flags=decision.flags,
        )

    mode = os.getenv("LLM_MODE", "mock").lower()
    if mode != "mock":
        raise HTTPException(
            status_code=501,
            detail="Live LLM_MODE is not wired in minimal starter; use LLM_MODE=mock.",
        )

    raw_payload = {
        "status": "answered",
        "answer": f"Mock grounded answer for: {decision.sanitized_text}",
        "citations": [
            Citation(
                source_id="doc-mock-01",
                title="Guardrail Harness Reference",
                snippet="Responses are validated against Pydantic on the server and Zod in E2E tests.",
                score=0.91,
            ).model_dump()
        ],
        "confidence": 0.89,
    }

    return validate_output_contract(
        raw_payload,
        prompt_version=payload.prompt_version,
        latency_ms=latency_ms,
        existing_flags=decision.flags,
    )