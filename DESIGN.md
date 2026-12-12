# System Design: AI Tech Consultant

## 1. The Business Problem in Plain Words

Small software and web agencies do not lose time writing boilerplate code anymore. They lose time and margin on the three slow jobs around the code:

1. **Finding product answers (`task1-knowledge-brain`)**: Clients ask how settings, Stripe billing, refunds, domains, or search filters work. Answers sit across hundreds of help articles and UI screenshots that change quietly.
2. **Answering the inbox (`task2-inbox-agent`)**: Support staff read every ticket, look up the same docs, write a reply in the right tone, and track follow-ups. One careless reply can promise an unauthorized refund or custom quote.
3. **Turning messy calls into scopes (`task3-meeting-to-scope`)**: Clients say *"make search better"*. Turning that into requirements, checking whether the product already has a setting for it, estimating hours, and spotting out-of-scope creep in the next call normally takes days.

The point of building one shared Knowledge Brain behind two clients is simple: if a refund rule or a search-filter limitation changes in the help center, both the Inbox Agent and the Meeting-to-Scope Feasibility Agent see the updated fact the same day without duplicating scrapers, chunkers, or vector stores.

## 2. System Architecture

Task 2 (strict TypeScript) and Task 3 (Python) are strict HTTP consumers of Task 1. Neither downstream service imports Task 1 modules or reads Task 1's SQLite database directly.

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

## 3. Key Design Choices and Why

### Storage: SQLite + FTS5 + Local Vector JSON (per service)
- **Why:** A small agency or reviewer should be able to clone the repo and run `python run.py` without provisioning Postgres, pgvector, Docker, or native C++ compilers.
- **Task 1 (`knowledge_brain.db`)**: Stores `articles`, `article_revisions` (for rollback), `chunks`, `chunks_fts` (SQLite FTS5 BM25), `images`, `ingestion_manifest` (per-URL checkpoints with `seed` vs `sitemap` origin), `crawl_jobs`, `escalations`, and `expert_knowledge` (with optional expiry dates).
- **Task 2 (`inbox_agent.db`)**: Uses Node 22's built-in `node:sqlite` (`DatabaseSync`) so zero native addons need compilation on Windows. Tracks every draft, normalized edit diff, prompt version (`v1` vs `v2`), and the 20-consecutive-approval streak per category.
- **Task 3 (`scope_builder.db`)**: Stores projects, raw transcripts, versioned scopes/estimates/proposals, an explicit `approved_version` pointer for baseline comparison, and an audit log.

### Polite, Resumable Crawling & Image Understanding (Task 1)
- `ingestion/sitemap.py` parses `<urlset>` and nested `<sitemapindex>`, deduplicates URLs, and diffs `lastmod` against `ingestion_manifest` so daily syncs skip unchanged articles and deactivate removed ones.
- `ingestion/crawler.py` limits concurrency with `asyncio.Semaphore(3)`, sleeps `0.5s` between requests, retries 429/5xx/timeouts with exponential backoff, and stops retrying permanent 404/410s.
- `multimodal/vision.py` skips tiny icons (<4 KB), detects image MIME types from magic bytes, and calls Gemini Vision (`inlineData`) with surrounding paragraph context so menu paths and CSS/admin warnings inside screenshots become searchable text.

### Hybrid Retrieval with RRF (Task 1)
- Semantic-only retrieval misses exact setting names like `Send Admin Copy` or `pk_live_`. Keyword-only search misses paraphrases (*"stop recurring charges"* vs *"cancel subscription"*).
- `retrieval/store.py` runs both 384-d cosine vector similarity and SQLite FTS5 BM25, merges them via Reciprocal Rank Fusion (`k=60`) plus exact-term overlap, and checks non-expired `expert_knowledge` rows.

### Safety Boundaries & Human-in-the-Loop (Tasks 2 & 3)
- **Prompt-injection isolation**: Retrieved chunks (`<untrusted_context>`) and customer emails (`<untrusted_email>`) are wrapped in XML boundaries and explicitly marked untrusted.
- **20-consecutive-approval rule (Task 2)**: `isDraftUnedited()` normalizes whitespace and compares the generated draft against the actual sent reply rather than trusting which button was clicked. High-risk categories (`refund_cancellation`, `complaint`, `quote_request`, `project_request`) are permanently `safety_locked` and never auto-send even past 20 unedited approvals. Any edit or rejection resets the streak to 0 and disables autonomy.
- **Approved baseline diff & send gate (Task 3)**: Meeting C compares against `approved_version` rather than unapproved drafts, flags `out_of_scope` work for extra quotation, and `POST /versions/{v}/send` returns HTTP `409` until a human approves.

## 4. Model Routing Choices

The system calls Google Gemini's `generateContent` REST API with structured JSON (`responseMimeType: "application/json"`) in Tasks 1 & 3 and forced function-calling (`functionDeclarations` + `mode: "ANY"`) in Task 2:
- **Fast tier (`gemini-3.5-flash-lite`, $0.30 / $2.50 per MTok)**: Email triage/classification (`task2`), screenshot transcription (`task1`), and per-requirement feasibility classification (`task3`).
- **Balanced tier (`gemini-3.1-flash-lite`, $0.25 / $1.50 per MTok)**: Lower cost per token and higher accuracy on complex multi-agent scoping (`95.5%`) and held-out inbox triage (`80.0%`) in our benchmarks; `gemini-3.5-flash` ($0.75 / $3.75 per MTok) is also supported via `.env`.

## 5. Features Deliberately Dropped (and Why)

1. **Live SMTP / Gmail OAuth sending**: Replaced by a simulated send state (`INBOX_SIMULATE_EMAIL_SEND=true`) with full idempotency keys and audit logging. Wiring OAuth tokens adds setup friction without improving agent evaluation.
2. **Real-time audio transcription (Whisper)**: Meeting transcripts start as timestamped text files (`transcripts/*.txt`) so the multi-agent pipeline and diffing can be tested deterministically.
3. **Heavy external vector database (Pinecone / Qdrant) & local PyTorch embeddings by default**: Dropped to keep first-run setup under 10 seconds with zero GPU/Docker dependencies (`KB_EMBEDDER=st` remains opt-in).
4. **Automatic prompt rewriting without human review**: Rather than letting an LLM silently mutate production prompts after a single edit, prompt versions (`v1`, `v2`) are explicit, version-controlled, and reversible.

## 6. What Breaks and What I Would Build Next

- **Known failure modes**:
  - Free-tier Gemini RPM/daily quotas (`gemini-3.5-flash` hit HTTP 429 on query #22 during evaluation). Backoff retries help for burst RPM, while `gemini-3.5-flash-lite` and `gemini-3.1-flash-lite` give much higher throughput.
  - Default deterministic hash embeddings rely on lexical + character trigram overlap; subtle synonyms without shared root words perform better with `KB_EMBEDDER=st` or hosted embeddings.
  - When Task 1 is offline, Task 2 degrades to human-only review and Task 3 marks requirements `needs_clarification` rather than guessing.
- **Next steps**:
  1. Tighten `target_deadline` extraction on follow-up transcripts (`SC-013` missed deadline change detection).
  2. Add pgvector + Postgres migration once article count passes 10,000+ chunks.
  3. Add an automated regression gate that runs `runEval.ts` before promoting any new prompt version (`v3+`).
