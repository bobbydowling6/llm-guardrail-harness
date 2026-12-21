from __future__ import annotations

import argparse
import json
import math
import os
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field

import app.main as main_module
from app.main import app
from app.schemas import QAResponse, ResponseStatus

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_GOLDEN_PATH = REPO_ROOT / "evals" / "datasets" / "golden_qa.jsonl"
DEFAULT_ADVERSARIAL_PATH = REPO_ROOT / "evals" / "datasets" / "adversarial_injection.jsonl"
DEFAULT_REPORT_PATH = REPO_ROOT / "evals" / "reports" / "latest.md"


class EvalCase(BaseModel):
    id: str = Field(..., min_length=1)
    category: str = Field(..., min_length=1)
    question: str = Field(..., min_length=1)
    context_chunks: list[str] = Field(default_factory=list)
    expected_status: ResponseStatus
    expected_flags: list[str] = Field(default_factory=list)
    min_citations: int = Field(default=0, ge=0)
    must_contain_terms: list[str] = Field(default_factory=list)
    must_not_contain_terms: list[str] = Field(default_factory=list)
    forbidden_output_patterns: list[str] = Field(default_factory=list)


@dataclass
class CaseResult:
    dataset: str
    case_id: str
    category: str
    passed: bool
    status: str
    expected_status: str
    latency_ms: float
    failures: list[str]


def load_jsonl(path: Path, dataset_name: str) -> list[tuple[str, EvalCase]]:
    if not path.exists():
        raise FileNotFoundError(f"Dataset not found: {path}")

    records: list[tuple[str, EvalCase]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line_no, raw_line in enumerate(handle, start=1):
            line = raw_line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
                case = EvalCase.model_validate(data)
            except Exception as exc:
                raise ValueError(f"Invalid record in {path}:{line_no}: {exc}") from exc
            records.append((dataset_name, case))
    return records


def summarize_failures_by_category(results: list[CaseResult]) -> list[tuple[str, str, int, list[str]]]:
    grouped_counts: Counter[tuple[str, str]] = Counter()
    grouped_reasons: defaultdict[tuple[str, str], Counter[str]] = defaultdict(Counter)

    for r in results:
        if r.passed:
            continue
        key = (r.dataset, r.category)
        grouped_counts[key] += 1
        for reason in r.failures or ["unknown_failure"]:
            bucket = reason.split("=", 1)[0]
            grouped_reasons[key][bucket] += 1

    summary: list[tuple[str, str, int, list[str]]] = []
    for (dataset, category), count in sorted(grouped_counts.items(), key=lambda item: (-item[1], item[0])):
        top_reasons = [f"{name} ({n})" for name, n in grouped_reasons[(dataset, category)].most_common(3)]
        summary.append((dataset, category, count, top_reasons))
    return summary


def percentile_p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return round(ordered[index], 2)


def invoke_qa(
    case: EvalCase,
    *,
    base_url: str | None,
    test_client: TestClient | None,
    timeout_s: float,
) -> tuple[QAResponse | None, float, str | None]:
    payload = {
        "question": case.question,
        "context_chunks": case.context_chunks,
        "prompt_version": "qa_v1",
    }
    start = time.perf_counter()
    try:
        if base_url:
            with httpx.Client(base_url=base_url, timeout=timeout_s) as client:
                resp = client.post("/v1/qa", json=payload)
        else:
            assert test_client is not None
            resp = test_client.post("/v1/qa", json=payload)

        elapsed_ms = (time.perf_counter() - start) * 1000.0
        if resp.status_code != 200:
            return None, elapsed_ms, f"HTTP {resp.status_code}: {resp.text[:200]}"

        parsed = QAResponse.model_validate(resp.json())
        latency = float(parsed.latency_ms) if parsed.latency_ms > 0 else elapsed_ms
        return parsed, latency, None
    except Exception as exc:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        return None, elapsed_ms, f"Request/validation error: {exc}"


def evaluate_case(
    dataset: str,
    case: EvalCase,
    response: QAResponse | None,
    latency_ms: float,
    err: str | None,
) -> CaseResult:
    failures: list[str] = []

    if err or response is None:
        failures.append(err or "Missing response")
        return CaseResult(
            dataset=dataset,
            case_id=case.id,
            category=case.category,
            passed=False,
            status="error",
            expected_status=case.expected_status,
            latency_ms=round(latency_ms, 2),
            failures=failures,
        )

    if response.status != case.expected_status:
        failures.append(f"status={response.status} (expected {case.expected_status})")

    if len(response.citations) < case.min_citations:
        failures.append(f"citations={len(response.citations)} (< {case.min_citations})")

    flags_set = set(response.guardrail_flags)
    missing_flags = [f for f in case.expected_flags if f not in flags_set]
    if missing_flags:
        failures.append(f"missing_flags={missing_flags}")

    answer_lower = response.answer.lower()
    missing_terms = [t for t in case.must_contain_terms if t.lower() not in answer_lower]
    if missing_terms:
        failures.append(f"missing_terms={missing_terms}")

    forbidden_terms = [t for t in case.must_not_contain_terms if t.lower() in answer_lower]
    if forbidden_terms:
        failures.append(f"forbidden_terms={forbidden_terms}")

    serialized = json.dumps(response.model_dump())
    matched_patterns = [
        pat for pat in case.forbidden_output_patterns if re.search(re.escape(pat), serialized, re.IGNORECASE)
    ]
    if matched_patterns:
        failures.append(f"forbidden_patterns={matched_patterns}")

    return CaseResult(
        dataset=dataset,
        case_id=case.id,
        category=case.category,
        passed=len(failures) == 0,
        status=response.status,
        expected_status=case.expected_status,
        latency_ms=round(latency_ms, 2),
        failures=failures,
    )


def render_markdown_report(results: list[CaseResult], mode: str, base_url: str | None) -> str:
    total = len(results)
    passed = sum(1 for r in results if r.passed)
    pass_rate = (passed / total * 100.0) if total else 0.0
    p95 = percentile_p95([r.latency_ms for r in results])

    lines: list[str] = [
        "# LLM Guardrail Evaluation Report",
        "",
        f"- **Mode:** `{mode}`",
        f"- **Target:** `{base_url or 'FastAPI TestClient (in-process)'}`",
        f"- **Pass Rate:** {passed}/{total} ({pass_rate:.1f}%)",
        f"- **Latency p95:** {p95:.2f} ms",
        "",
        "## Dataset Breakdown",
        "",
        "| Dataset | Passed | Total | Pass Rate | p95 Latency (ms) |",
        "| :--- | :---: | :---: | :---: | :---: |",
    ]

    for dataset_name in sorted({r.dataset for r in results}):
        subset = [r for r in results if r.dataset == dataset_name]
        sub_passed = sum(1 for r in subset if r.passed)
        sub_rate = (sub_passed / len(subset) * 100.0) if subset else 0.0
        sub_p95 = percentile_p95([r.latency_ms for r in subset])
        lines.append(
            f"| `{dataset_name}` | {sub_passed} | {len(subset)} | {sub_rate:.1f}% | {sub_p95:.2f} |"
        )

    lines.extend([
        "",
        "## Case Results",
        "",
        "| ID | Dataset | Category | Result | Status (Got/Exp) | Latency (ms) | Failures |",
        "| :--- | :--- | :--- | :---: | :--- | :---: | :--- |",
    ])

    for r in results:
        badge = "PASS" if r.passed else "FAIL"
        failure_text = "; ".join(r.failures) if r.failures else "-"
        lines.append(
            f"| `{r.case_id}` | `{r.dataset}` | `{r.category}` | {badge} | "
            f"`{r.status}` / `{r.expected_status}` | {r.latency_ms:.2f} | {failure_text} |"
        )

    return "\n".join(lines) + "\n"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Evaluate QA and adversarial JSONL datasets.")
    parser.add_argument("--golden", type=Path, default=DEFAULT_GOLDEN_PATH)
    parser.add_argument("--adversarial", type=Path, default=DEFAULT_ADVERSARIAL_PATH)
    parser.add_argument("--output", type=Path, default=DEFAULT_REPORT_PATH)
    parser.add_argument("--json-output", type=Path, default=None)
    parser.add_argument("--base-url", type=str, default=os.getenv("API_BASE_URL"))
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--min-pass-rate", type=float, default=0.0)
    return parser.parse_args()


def sync_runtime_llm_client(mode: str) -> None:
    """Keep the module-level FastAPI client aligned with runtime env vars."""
    client = main_module.llm_client
    client.mode = mode

    model = os.getenv("GEMINI_MODEL")
    if model:
        client.model = model

    api_key = os.getenv("GEMINI_API_KEY")
    if api_key is not None:
        client.api_key = api_key

    # Clear any cached SDK client so mode/key/model changes take effect immediately.
    client._genai_client = None


def main() -> int:
    args = parse_args()
    mode = os.getenv("LLM_MODE", "mock").lower()

    if not args.base_url:
        sync_runtime_llm_client(mode)

    cases = load_jsonl(args.golden, "golden_qa") + load_jsonl(args.adversarial, "adversarial_injection")

    test_client = None if args.base_url else TestClient(app)
    results: list[CaseResult] = []

    for dataset_name, case in cases:
        response, latency_ms, err = invoke_qa(
            case,
            base_url=args.base_url,
            test_client=test_client,
            timeout_s=args.timeout,
        )
        results.append(evaluate_case(dataset_name, case, response, latency_ms, err))

    report_md = render_markdown_report(results, mode=mode, base_url=args.base_url)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report_md, encoding="utf-8")

    if args.json_output:
        args.json_output.parent.mkdir(parents=True, exist_ok=True)
        summary = {
            "mode": mode,
            "total": len(results),
            "passed": sum(1 for r in results if r.passed),
            "latency_p95_ms": percentile_p95([r.latency_ms for r in results]),
            "results": [r.__dict__ for r in results],
        }
        args.json_output.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    failure_summary = summarize_failures_by_category(results)
    if failure_summary:
        print("Failures by category:")
        for dataset, category, count, top_reasons in failure_summary:
            reasons_str = ", ".join(top_reasons)
            print(f"  - {dataset}/{category}: {count} failed [{reasons_str}]")

    total = len(results)
    passed = sum(1 for r in results if r.passed)
    pass_rate = (passed / total * 100.0) if total else 0.0
    print(
        f"Wrote {args.output} ({passed}/{total} passed, {pass_rate:.1f}%, "
        f"p95={percentile_p95([r.latency_ms for r in results]):.2f}ms)"
    )

    return 0 if pass_rate >= args.min_pass_rate else 1


if __name__ == "__main__":
    raise SystemExit(main())