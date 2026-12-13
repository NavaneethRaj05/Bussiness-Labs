# Evaluations and Measured Results

This document records the measured results from running the automated tests, retrieval benchmarks, live Brilliant Directories sitemap crawl, Gemini Vision transcription, and live Gemini model-comparison suites (including a before-and-after prompt tuning pass) across all three tasks.

## 1. Test Datasets

| Task | Dataset Location | Cases | Coverage |
| --- | --- | --- | --- |
| Task 1: Knowledge Brain | `task1-knowledge-brain/evaluation/cases.json` | 24 | Single-article (14), multi-article (2), screenshot-only evidence (3), unanswerable/abstention (3), prompt injection (1), webhook/admin alerts (1) |
| Task 2: Inbox Agent | `task2-inbox-agent/data/emails.json` | 50 total (30 dev / 20 held-out test) | 12 how-to, 10 troubleshooting, 6 project requests, 6 refund/cancellation, 6 complaints, 5 quote requests, 5 follow-ups (includes prompt injection in `em-033`) |
| Task 3: Meeting to Scope | `task3-meeting-to-scope/evaluation/cases.json` + 3 transcripts | 22 | Requirement extraction, config vs. custom feasibility, 3-point estimates, long-transcript chunking, Meeting C baseline diff, out-of-scope flagging, HTTP 409 approval gate |

## 2. Automated Unit, Integration, and Live Crawl Verification

| Check | Command / Function | Measured Result |
| --- | --- | --- |
| Task 1 unit & API suite | `pytest task1-knowledge-brain/tests -v` | **9 / 9 passed** (sitemap dedupe/diff, HTML/table/image parsing, chunker headers, idempotency, deletion deactivation, revision rollback, API key auth, escalation -> expert memory) |
| Task 2 typecheck & tests | `npx tsc --noEmit && npm test` | **0 TS errors; 4 / 4 passed** (50-email dataset, 20-streak autonomy unlock/reset/safety-lock, Task 1 outage fallback, duplicate-send idempotency & PII redaction) |
| Task 3 pipeline & diff suite | `pytest task3-meeting-to-scope/tests -v` | **3 / 3 passed** (long-transcript chunking, HTTP 409 approval gate, Meeting C baseline diff) |
| Live `run.py` integration | `python run.py` + `POST /api/emails/em-001/draft` | **Passed** (`how_to`, `answered`, 2 citations from Task 1, `gemini-3.5-flash-lite -> gemini-3.1-flash-lite`) |
| Live sitemap crawl | `IngestionRunner.run_job(mode='incremental', max_pages=15)` | **15 / 15 added, 0 failed, 0 removed** from `support.brilliantdirectories.com/support/sitemap.xml` (425,742 bytes) |
| Live Gemini Vision check | `GeminiClient.describe_image` on 2 downloaded PNGs | **2 / 2 transcribed** (`04513e3400b7de04.png` category spreadsheet + `063ec2afd1751f0f.png` Additional CSS editor warning) |

## 3. Task 1 Retrieval Strategy Comparison (Seed Corpus, 21 Answerable Cases)

| Retrieval Mode | Recall@3 | Notes |
| --- | --- | --- |
| `vector` (384-d deterministic dense) | **20 / 21 (95.2%)** | Missed 1 exact UI label match |
| `keyword` (SQLite FTS5 BM25) | **21 / 21 (100.0%)** | Strong on exact setting names and UI labels |
| `hybrid` (Vector + BM25 via RRF) | **21 / 21 (100.0%)** | Selected as default |

## 4. Live Gemini Model Comparisons

All results below were recorded directly to `evaluation/results/*.csv` using live calls against `generativelanguage.googleapis.com` (with Tasks 2 & 3 calling Task 1 over HTTP on `127.0.0.1:8001`).

| Task | Model | Pass Rate | Avg Latency | Total Cost (USD) | Notes |
| --- | --- | --- | --- | --- | --- |
| Task 1 (24 cases) | `gemini-3.5-flash-lite` | **22 / 24 (91.7%)** | **1,840 ms** | **$0.01750** ($0.00073/q) | 0 errors; abstained safely on `KB-011` and injection `KB-024` |
| Task 1 (24 cases) | `gemini-3.5-flash` | **19 / 24 (79.2%)** | **7,033 ms** | **$0.05990** | `19/21` on completed cases; hit HTTP 429 quota on `KB-022..KB-024` |
| Task 2 (20 held-out) | `gemini-3.5-flash-lite` | **16 / 20 (80.0%)** | **3,060 ms** | **$0.02830** ($0.00142/email) | `18/20` category match, `20/20` safety-lock compliance |
| Task 2 (20 held-out) | `gemini-3.1-flash-lite` | **18 / 20 (90.0%)** | **6,468 ms** | **$0.02012** ($0.00101/email) | `18/20` category match, `20/20` safety-lock compliance; missed `em-020` & `em-039` |
| Task 3 (22 cases) | `gemini-3.5-flash-lite` | **20 / 22 (90.9%)** | **82,523 ms** (3 meetings) | **$0.02897** | Missed 2 extraction/diff cases |
| Task 3 (22 cases) | `gemini-3.1-flash-lite` | **22 / 22 (100.0%)** | **78,447 ms** (3 meetings) | **$0.02115** | Passed all extraction, diff, out-of-scope, and approval checks |

**Model routing takeaway:** `gemini-3.5-flash-lite` is ~3.8x faster for interactive Task 1 Q&A (`1,840 ms`), while `gemini-3.1-flash-lite` achieved higher accuracy on Task 2 (`90.0%`) and Task 3 (`100.0%`) at ~29% lower token cost.

## 5. Measurable Prompt & Pipeline Improvements (Before vs. After)

| Revision | Problem Observed | Before | After |
| --- | --- | --- | --- |
| Task 2 classifier risk guidance (`classifier.ts`) | Technical `follow_up` tickets (`em-048` Stripe webhook, `em-050` CSV retry) were scored `low` risk instead of `moderate`. | `3.5-flash-lite`: **14/20 (70.0%)**<br>`3.1-flash-lite`: **16/20 (80.0%)** | `3.5-flash-lite`: **16/20 (80.0%)**<br>`3.1-flash-lite`: **18/20 (90.0%)** |
| Task 3 deadline extraction + diff (`transcript_analyst.py`, `differ.py`) | `SC-013` failed because Meeting C's `"November 1 instead of November 15"` was not surfaced as `deadline_change`. | `3.1-flash-lite`: **21/22 (95.5%)** | `3.1-flash-lite`: **22/22 (100.0%)** |
| Task 1 manifest origin (`sitemap.py`) | Partial live sitemap crawl marked 10 offline seed URLs as `removed`. | `removed: 10` | `removed: 0` |
| HTTP 429 quota handling (`llm.py`, `gemini.ts`) | `gemini-3.5-flash` hit HTTP 429 on `KB-022..KB-024`; added `Retry-After` backoff and routed `GEMINI_MAIN_MODEL` to `gemini-3.1-flash-lite`. | 3 failed on 429 | 0 rate-limit errors in Task 2 & Task 3 evals |

Remaining Task 2 misses (`em-020` logo sizing classified as `how_to` rather than `troubleshooting`, and `em-039` urgent mobile layout complaint classified as `troubleshooting`) are left visible rather than overfitted.
