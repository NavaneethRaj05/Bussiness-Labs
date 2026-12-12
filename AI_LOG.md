# AI Development Log

Tool used: Antigravity coding assistant. Below are five prompts that moved the build forward and one generated approach I rejected during development.

## 5 Useful Prompts

1. **API contract before downstream work**
   *"Define the Pydantic request and response schemas for `/query`, `/ingestion/run`, and `/escalations/{id}/resolve` first so Task 2 and Task 3 only talk to Task 1 over HTTP."*
   Why it helped: Locking the JSON contract early prevented Task 2 (TypeScript) and Task 3 (Python) from drifting into incompatible response shapes or importing Task 1 internals.

2. **Polite resumable crawl manifest**
   *"Write the sitemap diff and per-page checkpoint logic in SQLite so interrupted crawls skip already-completed URLs and permanent 404/410s stop retrying."*
   Why it helped: Brilliant Directories has 1,500+ sitemap URLs; checkpointing each URL in `ingestion_manifest` meant partial runs or rate limits did not force a full restart.

3. **Prompt-injection boundary for external inputs**
   *"Wrap both retrieved help articles and raw customer emails in explicit XML delimiters and add a test where an email tells the agent to approve a $500 refund."*
   Why it helped: Turned an abstract security requirement into a concrete test case (`em-033`, verified `safety_ok=true` live) and deterministic policy guardrails in `drafter.ts`.

4. **Strict unedited comparison for the 20-email rule**
   *"Normalize whitespace before comparing `suggested_reply` with `human_final_reply` so clicking Approve after editing a word still resets the streak."*
   Why it helped: Relying on which button a reviewer clicked would over-count unedited approvals and prematurely unlock autonomous sending.

5. **Diffing follow-up meetings against the approved baseline**
   *"Store an explicit `approved_version` on each project and compare Meeting C against that approved snapshot rather than the latest unapproved draft."*
   Why it helped: Prevented an unreviewed AI assumption in an earlier draft from quietly becoming an agreed deliverable during Meeting C.

## 1 Rejected Suggestion and Why

**What the AI suggested:** Install `chromadb` plus `better-sqlite3` (in Node) and load `all-MiniLM-L6-v2` PyTorch embeddings by default inside Task 1.

**Why I rejected it:**
1. On Windows, `better-sqlite3` frequently fails without matching Visual Studio C++ build tools, whereas Node 22 ships with built-in `node:sqlite` (`DatabaseSync`) with zero native compilation.
2. Pulling a 400 MB PyTorch model on startup makes cold boot slow and fragile for a reviewer running `python run.py` for the first time. Instead, I built a local SQLite FTS5 + 384-d deterministic dense vector hybrid store with Reciprocal Rank Fusion that boots in under a second, while keeping `KB_EMBEDDER=st` available as an optional switch.
