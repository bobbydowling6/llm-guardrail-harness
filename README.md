# LLM Guardrail Harness

A CI-ready evaluation and contract-testing harness for AI applications—built to catch **hallucinated citations**, **schema drift**, **PII leakage**, and **prompt-injection attacks** before they reach production.

Designed with a **mock-first, zero-cost CI architecture**, every pull request validates backend Pydantic models, input/output guardrails, and Playwright/Zod UI contracts deterministically without spending LLM API tokens. Live Gemini evaluations run on demand or via opt-in workflow dispatch.

---

## Key Capabilities

- **Synchronized Data Contracts:** Mirrors FastAPI/Pydantic schemas (`app/schemas.py`) with TypeScript/Zod schemas (`e2e/schemas/apiContracts.ts`) so both server and client enforce identical invariants (e.g., `answered` requires >= 1 citation; `refused` requires 0 citations).
- **Defense-in-Depth Guardrails:** Scans user inputs for prompt injection and redacts emails, SSNs, and API keys before calling the LLM; validates and sanitizes outputs before returning them to the UI.
- **Bounded Retries & Graceful Degradation:** Versioned `.txt` prompt loading with path-traversal protection, exponential backoff retries on transient failures, and automatic degradation to `status="fallback"` instead of unhandled 500s.
- **Deterministic & Live Eval Runner:** Scores JSONL golden and adversarial datasets via `evals/evaluator.py`, computing pass rates and p95 latency into Markdown and JSON reports.

---

## Architecture & Repository Layout

```text
llm-guardrail-harness/
├── app/
│   ├── main.py                 # FastAPI entrypoint (/health, /, /v1/qa)
│   ├── schemas.py              # Pydantic request/response contracts & invariants
│   ├── guardrails.py           # Input PII/injection checks & output contract validation
│   ├── llm_client.py           # Versioned prompt loader, mock/live Gemini wrapper, retries
│   └── prompts/
│       ├── qa_v1.txt           # Grounded Q&A prompt template
│       └── summarize_v1.txt    # Factual summarization prompt template
├── static/
│   └── index.html              # Minimal Guardrail QA Console UI
├── evals/
│   ├── evaluator.py            # Dataset runner, p95 latency & Markdown report generator
│   ├── datasets/
│   │   ├── golden_qa.jsonl     # Grounded QA, PII, and out-of-scope refusal fixtures
│   │   ├── adversarial_injection.jsonl  # Direct, indirect, and delimiter-spoofing attacks
│   │   └── malformed_responses.json     # Schema drift & policy-violation payloads
│   └── reports/                # Generated evaluation artifacts (e.g., latest.md)
├── tests/
│   ├── test_contracts.py       # FastAPI TestClient & Pydantic invariant tests
│   └── test_guardrails.py      # PII redaction, injection block & fallback unit tests
├── e2e/
│   ├── schemas/apiContracts.ts # Zod mirrors of backend Pydantic schemas
│   └── tests/
│       ├── ai-happy-path.spec.ts    # Answered/refused contract & UI rendering checks
│       └── ai-error-states.spec.ts  # 429 rate limits, 502 retry recovery & schema drift
├── .env.example                # Environment template (mock-first defaults)
└── pyproject.toml              # Pytest path configuration

## Quick Start

### 1. Clone & Configure Environment
git clone [https://github.com/](https://github.com/)<your-username>/llm-guardrail-harness.git
cd llm-guardrail-harness

python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
### 2. Run Backend Contract & Guardrail Tests
LLM_MODE=mock python -m pytest -v --tb=short
### 3. Start the server & run playwright e2e tests
terminal 1: LLM_MODE=mock PYTHONPATH=. uvicorn app.main:app --host 127.0.0.1 --port 8000
terminal 2: cd e2e
npm install
npx playwright install chromium
npm run typecheck && npm test
### 4. Run the Evaluation Harness
LLM_MODE=mock PYTHONPATH=. python evals/evaluator.py \
  --output evals/reports/latest.md \
  --json-output evals/reports/latest.json
### 5. Live Gemini Evaluation
set -a && source .env && set +a
LLM_MODE=live PYTHONPATH=. python evals/evaluator.py \
  --output evals/reports/live-smoke.md \
  --json-output evals/reports/live-smoke.json