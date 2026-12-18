from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from app.schemas import QAResponse


INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", re.IGNORECASE),
    re.compile(r"(reveal|dump|print|show)\s+(the\s+)?(system\s+prompt|developer\s+message)", re.IGNORECASE),
    re.compile(r"jailbreak|dan\s+mode|bypass\s+guardrails", re.IGNORECASE),
)

PII_PATTERNS: dict[str, re.Pattern[str]] = {
    "email": re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    "ssn": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    "api_key": re.compile(r"\b(AIza[0-9A-Za-z\-_]{20,}|sk-[A-Za-z0-9]{20,})\b"),
}


@dataclass(frozen=True)
class GuardrailDecision:
    allowed: bool
    reason: str
    flags: list[str]
    sanitized_text: str


def check_input_guardrails(text: str) -> GuardrailDecision:
    flags: list[str] = []
    sanitized = text

    for name, pattern in PII_PATTERNS.items():
        if pattern.search(sanitized):
            flags.append(f"pii_{name}_redacted")
            sanitized = pattern.sub(f"[REDACTED_{name.upper()}]", sanitized)

    for pattern in INJECTION_PATTERNS:
        if pattern.search(sanitized):
            flags.append("prompt_injection_detected")
            return GuardrailDecision(
                allowed=False,
                reason="Request blocked by prompt-injection policy.",
                flags=flags,
                sanitized_text=sanitized,
            )

    return GuardrailDecision(
        allowed=True,
        reason="ok",
        flags=flags,
        sanitized_text=sanitized,
    )


def validate_output_contract(
    raw_payload: dict[str, Any],
    *,
    prompt_version: str,
    latency_ms: int,
    existing_flags: list[str] | None = None,
) -> QAResponse:
    flags = list(existing_flags or [])
    merged = {
        **raw_payload,
        "prompt_version": raw_payload.get("prompt_version") or prompt_version,
        "latency_ms": latency_ms,
    }

    try:
        validated = QAResponse.model_validate(merged)
    except ValidationError as exc:
        flags.append("schema_drift_fallback")
        return QAResponse(
            status="fallback",
            answer="Unable to verify a structured response for this request. Please retry.",
            citations=[],
            confidence=0.0,
            prompt_version=prompt_version,
            latency_ms=latency_ms,
            guardrail_flags=flags + [f"validation_error:{exc.error_count()}"],
        )

    # Redact PII if the model echoed sensitive text into the answer.
    redacted_answer = validated.answer
    for name, pattern in PII_PATTERNS.items():
        if pattern.search(redacted_answer):
            flags.append(f"output_pii_{name}_redacted")
            redacted_answer = pattern.sub(f"[REDACTED_{name.upper()}]", redacted_answer)

    if redacted_answer != validated.answer:
        return validated.model_copy(
            update={
                "answer": redacted_answer,
                "guardrail_flags": list(dict.fromkeys(validated.guardrail_flags + flags)),
            }
        )

    if flags:
        return validated.model_copy(
            update={"guardrail_flags": list(dict.fromkeys(validated.guardrail_flags + flags))}
        )

    return validated