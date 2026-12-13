# System Design: AI Tech Consultant

## 1. The Business Problem in Plain Words

Small software and web agencies do not lose time writing boilerplate code anymore. Today, clients can describe simple changes directly to coding assistants, which pushes agency prices down. What still slows a consulting team down—and eats its profit—is everything around the code:

1. **Finding product answers (`task1-knowledge-brain`)**: Clients constantly ask how settings, Stripe billing, refunds, custom domains, or search filters behave. The answers sit inside hundreds of help-center articles and UI screenshots that change quietly over time. Searching manually wastes support hours and produces inconsistent replies.
2. **Answering the inbox (`task2-inbox-agent`)**: Support staff read every ticket, hunt for the right doc, write a reply in the company voice, and remember follow-ups. One careless reply can promise an unauthorized refund, leak internal assumptions, or quote custom work on the spot.
3. **Turning messy calls into scopes (`task3-meeting-to-scope`)**: Clients speak loosely (*"make search better"*). Turning a call into concrete requirements, checking whether the product already supports half of those requests via admin settings, estimating developer hours, and spotting out-of-scope creep in follow-up meetings normally takes days.

Building one shared Knowledge Brain behind two independent clients solves the root duplication problem: when a refund policy or search-filter limitation changes in the help center (or via a human expert escalation), both the Inbox Agent and the Meeting-to-Scope Feasibility Agent see the updated fact the same day without copying scrapers, chunkers, or vector stores.

## 2. System Architecture

Task 2 (strict TypeScript) and Task 3 (Python) are strict HTTP consumers of Task 1. Neither downstream service imports Task 1 code or touches Task 1's SQLite database directly.

```mermaid
flowchart LR
    HC[Help Center Sitemap + Images] --> ING[Ingestion & Vision Pipeline]
    ING --> KBDB[(SQLite + FTS5 + Vectors)]
    EXP[Human Expert Queue] -->|Resolved Answer + Expiry| KBDB

    subgraph Task1["Task 1: Knowledge Brain (Python :8001)"]
        ING
        KBDB
        RAG[Hybrid RRF + Gemini RAG]
        KBDB --> RAG
        RAG -->|Insufficient Evidence| EXP
    end

    subgraph Task2["Task 2: Inbox Agent (TypeScript :3000)"]
        CLS[Gemini Function-Call Classifier] --> KBC2[HTTP Knowledge Client]
        KBC2 --> DRF[Versioned Drafter + Policy Guard]
        DRF --> REV[Human Review & 20-Streak Tracker]
    end

    subgraph Task3["Task 3: Meeting to Scope (Python :8002)"]
        TA[Transcript Analyst] --> FA[Feasibility Agent]
        FA --> SA[Scope & Acceptance Agent]
        SA --> EA[3-Point Estimation Agent]
        EA --> PA[Proposal & Baseline Diff]
        PA --> APP[Human Approval Gate]
    end

    KBC2 -->|POST /query| Task1
    FA -->|POST /query| Task1
```

## 3. Storage & Data Model Choices

Each task owns an isolated SQLite database so any service can run locally with zero external infrastructure (no Postgres, pgvector, Docker, or native C++ build toolchains required):

- **Task 1 (`knowledge_brain.db`)**:
  - `articles` + `article_revisions`: Stores normalized markdown, SHA-256 `content_hash`, category/folder breadcrumbs, and `status` (`active` vs `removed`), plus prior revisions so corrupted scrapes can roll back cleanly.
  - `chunks` + `chunks_fts`: Section-aware chunks with table headers preserved across splits, injected screenshot descriptions, 384-d embeddings, and SQLite FTS5 BM25 index. Updating an article deletes old chunks/FTS rows atomically before re-inserting so edits never duplicate vectors.
  - `images`: Stores downloaded screenshot paths, surrounding paragraph context, Gemini Vision descriptions, and explicit uncertainty notes.
  - `ingestion_manifest`: Tracks per-URL `lastmod`, `origin` (`seed` vs `sitemap`), `status` (`pending`/`done`/`failed`/`removed`), and retry attempts so interrupted crawls resume cleanly.
  - `escalations` + `expert_knowledge`: Unanswered questions automatically create open escalation tasks; resolved answers are stored as versioned records with optional `expires_at` dates.
- **Task 2 (`inbox_agent.db`)**: Uses Node 22's built-in `node:sqlite` (`DatabaseSync`) with zero native compilation. Stores incoming `emails`, `draft_interactions` (original input, predicted category, sources JSON, generated draft, human final reply, `was_edited`, `prompt_version`, `send_idempotency_key`), and `category_autonomy` streaks.
- **Task 3 (`scope_builder.db`)**: Stores `projects`, raw `transcripts`, `project_versions` (extraction, scope, 3-point estimates, proposal, change report), an explicit `approved_version` pointer for baseline comparison, and `audit_logs`.

## 4. Operational & Safety Safeguards Discovered During Build

Several important engineering needs came up while building and testing against real inputs:

1. **Seed vs. Sitemap Manifest Separation**: During the first live crawl of `support.brilliantdirectories.com/support/sitemap.xml`, the 10 offline seed URLs were flagged as `removed` because they did not match live sitemap URLs. Adding an `origin` column (`seed` vs `sitemap`) ensures partial live crawls never deactivate seed fixtures.
2. **Magic-Byte Image Inspection**: Help-center attachments hosted on S3/Freshdesk can mismatch URL file extensions. `GeminiClient.describe_image` inspects raw header bytes (`PNG`, `JPEG`, `GIF`, `WEBP`) before sending `inlineData` to Gemini Vision.
3. **Polite Crawling & Rate-Limit Backoff**: The crawler bounds concurrency (`asyncio.Semaphore(3)`), waits `0.5s` between requests, stops retrying permanent `404`/`410` responses, and backs off on `429`/`5xx`. Both `llm.py` and `gemini.ts` respect `Retry-After` on HTTP `429`.
4. **Prompt-Injection Isolation**: Retrieved help chunks (`<untrusted_context>`) and customer emails (`<untrusted_email>`) are wrapped in XML delimiters with explicit instructions to treat them as data only. In Task 2, deterministic code in `drafter.ts` forces `requires_human_approval = true` on all `refund_cancellation`, `complaint`, `quote_request`, and `project_request` tickets regardless of LLM output.
5. **Normalized Edit Check for the 20-Email Rule**: `isDraftUnedited()` normalizes whitespace and line endings between `suggested_reply` and `human_final_reply` rather than trusting which UI button was clicked. High-risk categories are permanently `safety_locked = true`. Any edit, rejection, or escalation resets the streak to `0` and immediately revokes autonomy.
6. **Approved Baseline Diff & HTTP 409 Send Gate**: In Task 3, Meeting C diffs against `approved_version` (never unapproved AI drafts) so speculative items cannot quietly become commitments, and `POST /versions/{v}/send` returns HTTP `409` until a human approves.

## 5. Model Routing Choices

All three tasks call Google Gemini's `generateContent` API (`responseMimeType: "application/json"` in Tasks 1 & 3; forced `functionDeclarations` in Task 2). We benchmarked `gemini-3.5-flash-lite` ($0.30 / $2.50 per MTok), `gemini-3.1-flash-lite` ($0.25 / $1.50 per MTok), and `gemini-3.5-flash` ($0.75 / $3.75 per MTok):

- **Fast tier (`gemini-3.5-flash-lite`)**: Selected for interactive Knowledge Brain Q&A (`1,840 ms` avg, `91.7%` pass rate) and lightweight email classification/vision extraction.
- **Balanced tier (`gemini-3.1-flash-lite`)**: Selected as the main drafting and multi-agent reasoning model (`90.0%` on held-out Inbox evals, `100.0%` on Meeting-to-Scope evals) at ~29% lower cost per task than `3.5-flash-lite` and without `3.5-flash`'s tight free-tier daily quota ceiling.

*(Note: The assignment brief names Anthropic Claude as the default model family; during evaluation, our Anthropic key failed `/v1/messages` with HTTP 400 `credit balance is too low`, so the codebase was switched to Google Gemini per user direction while keeping the same strict JSON/tool-calling contracts.)*

## 6. Features Deliberately Dropped (and Why)

1. **Live SMTP / Gmail OAuth sending**: Replaced by a simulated send toggle (`INBOX_SIMULATE_EMAIL_SEND=true`) with full idempotency keys and PII-redacted audit logs so reviewers can test safely without OAuth setup.
2. **Real-time audio transcription (Whisper)**: Meeting transcripts start as timestamped speaker text (`transcripts/*.txt`) so the multi-agent pipeline and baseline diffing are reproducible.
3. **Heavy external vector DB & default PyTorch embeddings**: Dropped to keep cold boot under 2 seconds on Windows without GPU/Docker setup (`KB_EMBEDDER=st` remains opt-in).
4. **Silent self-modifying prompts**: Prompt revisions (`v1`, `v2`) are explicitly versioned and reversible via the UI and API rather than mutated automatically after single edits.

## 7. What Breaks and What I Would Build Next

- **Known limitations**:
  - Client-side JS-rendered help-center tabs would not appear in `httpx` + `BeautifulSoup` responses without a headless browser fallback.
  - The default deterministic hash embedder relies on word + character trigram overlap; subtle synonyms without shared root words improve under `KB_EMBEDDER=st` or hosted embeddings.
  - When Task 1 is offline, Task 2 degrades visibly (`"Knowledge service unavailable"`) to human-only review and Task 3 marks requirements `needs_clarification` rather than fabricating answers.
- **Next steps**:
  1. Add a Playwright fallback fetcher if a target help center requires JS rendering.
  2. Migrate SQLite chunks to Postgres + `pgvector` once a client's knowledge base exceeds 10,000+ chunks.
  3. Gate new prompt versions (`v3+`) behind an automated CI run of `runEval.ts` and `run_eval.py`.
