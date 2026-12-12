# Evaluations and Measured Results

This document records the measured results from running the automated tests, retrieval benchmarks, live Brilliant Directories sitemap crawl, Gemini Vision transcription, and live Gemini model-comparison suites across all three tasks.

## 1. Test Datasets

| Task | Dataset Location | Cases | Coverage |
| --- | --- | --- | --- |
| Task 1: Knowledge Brain | `task1-knowledge-brain/evaluation/cases.json` | 24 | Single-article (14), multi-article (2), screenshot-only evidence (3), unanswerable/abstention (3), prompt injection (1), webhook/admin alerts (1) |
| Task 2: Inbox Agent | `task2-inbox-agent/data/emails.json` | 50 total (30 dev / 20 held-out test) | 12 how-to, 10 troubleshooting, 6 project requests, 6 refund/cancellation, 6 complaints, 5 quote requests, 5 follow-ups (includes prompt injection in `em-033`) |
| Task 3: Meeting to Scope | `task3-meeting-to-scope/evaluation/cases.json` + 3 transcripts | 22 | Requirement extraction, config vs. custom feasibility, 3-point estimates, long-transcript chunking, Meeting C baseline diff, out-of-scope flagging, HTTP 409 approval gate |

## 2. Automated Unit, Integration, and Crawl Verification

| Check | Command / Function | Measured Result |
| --- | --- | --- |
| Task 1 unit & API suite | `pytest task1-knowledge-brain/tests -v` | **9 / 9 passed** (sitemap dedupe/diff, HTML/table/image parsing, chunker headers, idempotency, deletion deactivation, revision rollback, API key auth, escalation -> expert memory) |
| Task 2 typecheck & tests | `npx tsc --noEmit && npm test` | **0 TS errors; 4 / 4 passed** (50-email dataset, 20-streak autonomy unlock/reset/safety-lock, Task 1 outage fallback, duplicate-send idempotency & PII redaction) |
| Task 3 pipeline & diff suite | `pytest task3-meeting-to-scope/tests -v` | **3 / 3 passed** (long-transcript chunking, HTTP 409 approval gate, Meeting C baseline diff) |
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
| Task 2 (20 held-out) | `gemini-3.5-flash-lite` | **14 / 20 (70.0%)** | **2,929 ms** | **$0.02794** ($0.00140/email) | `18/20` category match, `20/20` safety-lock compliance; 4 risk-level misses (`low` vs `moderate`) |
| Task 2 (20 held-out) | `gemini-3.1-flash-lite` | **16 / 20 (80.0%)** | **6,394 ms** | **$0.01973** ($0.00099/email) | `18/20` category match, `20/20` safety-lock compliance; 2 follow-up risk misses |
| Task 3 (22 cases) | `gemini-3.5-flash-lite` | **20 / 22 (90.9%)** | **58,519 ms** (3 meetings) | **$0.03106** | Missed `SC-003` (`semantic search`) and `SC-013` (deadline change) |
| Task 3 (22 cases) | `gemini-3.1-flash-lite` | **21 / 22 (95.5%)** | **76,936 ms** (3 meetings) | **$0.02069** | Captured all Meeting A/B/C requirements; missed `SC-013` (deadline change) |

**Model routing takeaway:** `gemini-3.5-flash-lite` is ~2.2–3.8x faster for interactive Task 1 Q&A (`1,840 ms` vs `7,033 ms`), while `gemini-3.1-flash-lite` scored higher on complex multi-step Task 2 (`80.0%` vs `70.0%`) and Task 3 (`95.5%` vs `90.9%`) at ~30% lower token cost.

## 5. Real Failures Observed and Mitigations

1. **HTTP 429 quota ceiling on `gemini-3.5-flash` (`KB-022..KB-024`)**: Rapid back-to-back calls triggered free-tier rate limits. Added `Retry-After` aware exponential backoff in `llm.py` / `gemini.ts`, switched default `GEMINI_MAIN_MODEL` to `gemini-3.1-flash-lite`, and added configurable inter-case pacing in eval scripts.
2. **Follow-up deadline detection miss (`SC-013`)**: Both models missed `deadline_change` on Meeting C (`"November 1 instead of November 15"`), because `target_deadline` was not consistently extracted as a normalized date field on Meeting A (`"November 15"`). Next fix: enforce an explicit `deadline_iso` date extraction rule in `transcript_analyst.py`.
3. **Subjective `complaint` vs `troubleshooting` boundary (`em-020`, `em-039`)**: Both models labeled *"Mobile layout is broken... Fix this immediately"* (`em-039`) as `troubleshooting` rather than `complaint`. In production, routing both through human review when urgency is `urgent` prevents mishandling.
4. **Seed articles flagged `removed` during partial live crawl**: Fixed in `ingestion/sitemap.py` by tagging manifest rows with `origin` (`seed` vs `sitemap`), bringing false removals from `10` down to `0`.
