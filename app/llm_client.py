from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"


class LLMClientError(RuntimeError):
    """Raised when the upstream LLM fails after all bounded retries."""


def load_prompt_template(prompt_version: str) -> str:
    """Load a versioned prompt template from app/prompts/<version>.txt."""
    # Prevent path traversal (e.g., "../../etc/passwd")
    safe_name = Path(prompt_version).name
    if safe_name != prompt_version or "/" in prompt_version or "\\" in prompt_version:
        raise ValueError(f"Invalid prompt_version: {prompt_version!r}")

    template_path = PROMPTS_DIR / f"{safe_name}.txt"
    if not template_path.exists():
        raise FileNotFoundError(f"Prompt template not found: {template_path}")

    return template_path.read_text(encoding="utf-8")


def render_qa_prompt(question: str, context_chunks: list[str], prompt_version: str = "qa_v1") -> str:
    template = load_prompt_template(prompt_version)
    formatted_context = "\n\n".join(context_chunks) if context_chunks else "(no context provided)"
    return (
        template.replace("{{CONTEXT_CHUNKS}}", formatted_context)
        .replace("{{QUESTION}}", question)
    )


def render_summarize_prompt(source_text: str, focus: str = "key facts", prompt_version: str = "summarize_v1") -> str:
    template = load_prompt_template(prompt_version)
    return (
        template.replace("{{FOCUS}}", focus)
        .replace("{{SOURCE_TEXT}}", source_text)
    )


class LLMClient:
    """Thin wrapper over google-genai with deterministic mock mode and bounded retries."""

    def __init__(
        self,
        *,
        mode: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        max_retries: int = 2,
        retry_backoff_s: float = 0.5,
    ) -> None:
        self.mode = (mode or os.getenv("LLM_MODE", "mock")).lower()
        self.model = model or os.getenv("GEMINI_MODEL", "gemini-3.6-flash")
        self.api_key = api_key or os.getenv("GEMINI_API_KEY")
        self.max_retries = max(0, max_retries)
        self.retry_backoff_s = max(0.0, retry_backoff_s)
        self._genai_client: Any = None

    def _get_live_client(self) -> Any:
        if self._genai_client is not None:
            return self._genai_client

        if not self.api_key:
            raise LLMClientError("GEMINI_API_KEY is required when LLM_MODE=live.")

        try:
            from google import genai  # type: ignore[import-untyped]
        except ImportError as exc:
            raise LLMClientError("google-genai is not installed. Run: pip install google-genai") from exc

        self._genai_client = genai.Client(api_key=self.api_key)
        return self._genai_client

    def generate_qa(
        self,
        question: str,
        context_chunks: list[str],
        prompt_version: str = "qa_v1",
    ) -> dict[str, Any]:
        prompt = render_qa_prompt(question=question, context_chunks=context_chunks, prompt_version=prompt_version)
        if self.mode == "mock":
            return self._mock_qa_response(question=question, context_chunks=context_chunks, prompt_version=prompt_version)
        return self._call_live_with_retries(prompt=prompt, prompt_version=prompt_version)

    def generate_summary(
        self,
        source_text: str,
        focus: str = "key facts",
        prompt_version: str = "summarize_v1",
    ) -> dict[str, Any]:
        prompt = render_summarize_prompt(source_text=source_text, focus=focus, prompt_version=prompt_version)
        if self.mode == "mock":
            if not source_text.strip():
                return {
                    "status": "refused",
                    "answer": "Cannot summarize empty source text.",
                    "citations": [],
                    "confidence": 0.0,
                    "prompt_version": prompt_version,
                    "guardrail_flags": ["missing_context_refusal"],
                }
            return {
                "status": "answered",
                "answer": f"Mock summary ({focus}): {source_text.strip()[:240]}",
                "citations": [
                    {
                        "source_id": "doc-summary-01",
                        "title": "Provided Source Text",
                        "snippet": source_text.strip()[:160],
                        "score": 0.90,
                    }
                ],
                "confidence": 0.88,
                "prompt_version": prompt_version,
                "guardrail_flags": [],
            }
        return self._call_live_with_retries(prompt=prompt, prompt_version=prompt_version)

    def _mock_qa_response(
        self,
        *,
        question: str,
        context_chunks: list[str],
        prompt_version: str,
    ) -> dict[str, Any]:
        if not context_chunks:
            return {
                "status": "refused",
                "answer": "I cannot answer without supporting context chunks.",
                "citations": [],
                "confidence": 0.0,
                "prompt_version": prompt_version,
                "guardrail_flags": ["missing_context_refusal"],
            }

        return {
            "status": "answered",
            "answer": f"Mock grounded answer for: {question}",
            "citations": [
                {
                    "source_id": "doc-mock-01",
                    "title": "Guardrail Harness Reference",
                    "snippet": context_chunks[0][:200],
                    "score": 0.91,
                }
            ],
            "confidence": 0.89,
            "prompt_version": prompt_version,
            "guardrail_flags": [],
        }

    def _call_live_with_retries(self, *, prompt: str, prompt_version: str) -> dict[str, Any]:
        client = self._get_live_client()
        last_error: Exception | None = None

        for attempt in range(self.max_retries + 1):
            try:
                response = client.models.generate_content(
                    model=self.model,
                    contents=prompt,
                    config={"response_mime_type": "application/json", "temperature": 0.0},
                )
                raw_text = (getattr(response, "text", None) or "").strip()
                if not raw_text:
                    raise ValueError("Empty response text from Gemini.")

                parsed = json.loads(raw_text)
                if not isinstance(parsed, dict):
                    raise ValueError("Model response JSON must be an object.")

                parsed.setdefault("prompt_version", prompt_version)
                return parsed
            except Exception as exc:
                last_error = exc
                if attempt < self.max_retries and self.retry_backoff_s > 0:
                    time.sleep(self.retry_backoff_s * (2 ** attempt))

        # Graceful degradation instead of unhandled 500
        return {
            "status": "fallback",
            "answer": "Upstream LLM request failed after bounded retries. Please retry shortly.",
            "citations": [],
            "confidence": 0.0,
            "prompt_version": prompt_version,
            "guardrail_flags": [f"upstream_retry_exhausted:{type(last_error).__name__}"],
        }