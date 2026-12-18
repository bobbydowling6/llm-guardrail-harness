from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field, field_validator, model_validator


ResponseStatus = Literal["answered", "refused", "fallback"]


class Citation(BaseModel):
    source_id: str = Field(..., min_length=1, max_length=128)
    title: str = Field(..., min_length=1, max_length=256)
    snippet: str = Field(..., min_length=1, max_length=1000)
    score: float = Field(..., ge=0.0, le=1.0)


class QARequest(BaseModel):
    question: str = Field(..., min_length=3, max_length=2000)
    context_chunks: list[str] = Field(default_factory=list, max_length=20)
    prompt_version: str = Field(default="qa_v1", min_length=1, max_length=64)

    @field_validator("question")
    @classmethod
    def strip_and_validate_question(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("question cannot be blank")
        return cleaned


class QAResponse(BaseModel):
    status: ResponseStatus
    answer: str = Field(..., min_length=1, max_length=4000)
    citations: list[Citation] = Field(default_factory=list)
    confidence: float = Field(..., ge=0.0, le=1.0)
    prompt_version: str = Field(..., min_length=1, max_length=64)
    latency_ms: int = Field(..., ge=0)
    guardrail_flags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_refusal_and_citations(self) -> "QAResponse":
        if self.status == "refused" and self.citations:
            raise ValueError("refused responses must not include citations")
        if self.status == "answered" and not self.citations:
            raise ValueError("answered responses must include at least one citation")
        return self