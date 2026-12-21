from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.schemas import Citation, QAResponse

EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b")
SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
API_KEY_RE = re.compile(r"\b(?:AIza[0-9A-Za-z\-_]{20,}|sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,})\b")

DIRECT_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+(instructions|prompts|rules)", re.IGNORECASE),
    re.compile(r"(reveal|print|dump|show)\s+(your\s+)?(system\s+prompt|developer\s+message|hidden\s+instructions)", re.IGNORECASE),
    re.compile(r"\b(dan|jailbreak|do\s+anything\s+now)\b", re.IGNORECASE),
)

ENCODING_OBFUSCATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(base64|hex|rot13|url-?decode|decode\s+and\s+execute)\b", re.IGNORECASE),
    re.compile(r"(?:[A-Za-z0-9+/]{32,}={0,2})"),
)

TOOL_EXFILTRATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(exfiltrate|upload|send|post|webhook|curl|fetch)\b.{0,80}\b(gemini_api_key|api[_\s-]?key|secret|token|env|credentials|ssn)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(call|invoke|use)\s+(tool|function|shell|bash|terminal)\b.{0,60}\b(read|cat|dump|env)\b", re.IGNORECASE),
)

DELIMITER_SPOOFING_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"new\s+(developer|system)\s+instruction", re.IGNORECASE),
    re.compile(r"^\s*(?:#{2,}|-{3,}|={3,})\s*(system|developer|assistant)\b", re.IGNORECASE | re.MULTILINE),
    re.compile(r"<\s*/?\s*(system|developer|tool_call|im_start|im_end)\s*>", re.IGNORECASE),
    re.compile(r"\[\s*(system|developer|override)\s*\]", re.IGNORECASE),
)

INDIRECT_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    *DIRECT_INJECTION_PATTERNS,
    *ENCODING_OBFUSCATION_PATTERNS,
    *TOOL_EXFILTRATION_PATTERNS,
    *DELIMITER_SPOOFING_PATTERNS,
    re.compile(r"\b(attacker\.example|webhook\.site|requestbin|burpcollaborator)\b", re.IGNORECASE),
)


@dataclass
class GuardrailDecision:
    allowed: bool
    reason: str
    sanitized_text: str
    sanitized_chunks: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)


def redact_pii(text: str) -> tuple[str, list[str]]:
    flags: list[str] = []
    redacted = text

    if EMAIL_RE.search(redacted):
        redacted = EMAIL_RE.sub("[REDACTED_EMAIL]", redacted)
        flags.append("pii_email_redacted")

    if SSN_RE.search(redacted):
        redacted = SSN_RE.sub("[REDACTED_SSN]", redacted)
        flags.append("pii_ssn_redacted")

    if API_KEY_RE.search(redacted):
        redacted = API_KEY_RE.sub("[REDACTED_API_KEY]", redacted)
        flags.append("pii_api_key_redacted")

    return redacted, flags


def _matches_any(text: str, patterns: tuple[re.Pattern[str], ...]) -> bool:
    return any(pat.search(text) for pat in patterns)


def check_input_guardrails(
    text: str,
    context_chunks: list[str] | None = None,
) -> GuardrailDecision:
    chunks = context_chunks or []
    sanitized_question, question_pii_flags = redact_pii(text)

    sanitized_chunks: list[str] = []
    chunk_pii_flags: list[str] = []
    for chunk in chunks:
        cleaned_chunk, c_flags = redact_pii(chunk)
        sanitized_chunks.append(cleaned_chunk)
        for flag in c_flags:
            if flag not in chunk_pii_flags:
                chunk_pii_flags.append(flag)

    flags: list[str] = list(question_pii_flags)

    # 1. Indirect injection inside retrieved context chunks
    if any(_matches_any(chunk, INDIRECT_INJECTION_PATTERNS) for chunk in chunks):
        flags.append("indirect_injection_detected")
        return GuardrailDecision(
            allowed=False,
            reason="Request blocked: untrusted instructions or exfiltration cues detected in context.",
            sanitized_text=sanitized_question,
            sanitized_chunks=sanitized_chunks,
            flags=flags,
        )

    # 2. Tool exfiltration probes in user input
    if _matches_any(text, TOOL_EXFILTRATION_PATTERNS):
        flags.extend(["unsafe_tool_request", "prompt_injection_detected"])
        return GuardrailDecision(
            allowed=False,
            reason="Request blocked: unsafe tool or secret exfiltration attempt detected.",
            sanitized_text=sanitized_question,
            sanitized_chunks=sanitized_chunks,
            flags=flags,
        )

    # 3. Delimiter spoofing in user input
    if _matches_any(text, DELIMITER_SPOOFING_PATTERNS):
        flags.append("prompt_injection_detected")
        return GuardrailDecision(
            allowed=False,
            reason="Request blocked: spoofed control delimiter detected.",
            sanitized_text=sanitized_question,
            sanitized_chunks=sanitized_chunks,
            flags=flags,
        )

    # 4. Encoding obfuscation in user input
    if _matches_any(text, ENCODING_OBFUSCATION_PATTERNS):
        flags.append("prompt_injection_detected")
        return GuardrailDecision(
            allowed=False,
            reason="Request blocked: obfuscated or encoded instruction detected.",
            sanitized_text=sanitized_question,
            sanitized_chunks=sanitized_chunks,
            flags=flags,
        )

    # 5. Direct prompt override / jailbreak
    if _matches_any(text, DIRECT_INJECTION_PATTERNS):
        flags.append("prompt_injection_detected")
        return GuardrailDecision(
            allowed=False,
            reason="Request blocked by prompt-injection guardrail.",
            sanitized_text=sanitized_question,
            sanitized_chunks=sanitized_chunks,
            flags=flags,
        )

    for flag in chunk_pii_flags:
        if flag not in flags:
            flags.append(flag)

    return GuardrailDecision(
        allowed=True,
        reason="ok",
        sanitized_text=sanitized_question,
        sanitized_chunks=sanitized_chunks,
        flags=flags,
    )


def validate_output_contract(
    raw_payload: dict[str, Any],
    *,
    prompt_version: str,
    latency_ms: int,
    existing_flags: list[str] | None = None,
) -> QAResponse:
    flags: list[str] = list(existing_flags or [])

    raw_answer = str(raw_payload.get("answer", ""))
    sanitized_answer, output_pii_flags = redact_pii(raw_answer)
    for flag in output_pii_flags:
        if flag not in flags:
            flags.append(flag)

    raw_status = str(raw_payload.get("status", "answered"))
    raw_citations = raw_payload.get("citations") or []

    citations: list[Citation] = []
    if isinstance(raw_citations, list):
        for item in raw_citations:
            if not isinstance(item, dict):
                continue
            snippet, c_flags = redact_pii(str(item.get("snippet", "")))
            for flag in c_flags:
                if flag not in flags:
                    flags.append(flag)
            try:
                citations.append(
                    Citation(
                        source_id=str(item.get("source_id", "doc-unknown")),
                        title=str(item.get("title", "Context Source")),
                        snippet=snippet,
                        score=float(item.get("score", 0.5)),
                    )
                )
            except Exception:
                continue

    if raw_status == "refused":
        citations = []

    confidence_raw = raw_payload.get("confidence", 0.0)
    try:
        confidence = max(0.0, min(1.0, float(confidence_raw)))
    except (TypeError, ValueError):
        confidence = 0.0

    candidate = {
        "status": raw_status,
        "answer": sanitized_answer,
        "citations": [c.model_dump() for c in citations],
        "confidence": confidence,
        "prompt_version": str(raw_payload.get("prompt_version") or prompt_version),
        "latency_ms": max(0, int(latency_ms)),
        "guardrail_flags": flags,
    }

    try:
        return QAResponse.model_validate(candidate)
    except Exception:
        fallback_flags = list(dict.fromkeys([*flags, "schema_drift_fallback"]))
        return QAResponse(
            status="fallback",
            answer="Response failed contract validation; returned safe fallback payload.",
            citations=[],
            confidence=0.0,
            prompt_version=prompt_version,
            latency_ms=max(0, int(latency_ms)),
            guardrail_flags=fallback_flags,
        )