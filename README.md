# AI Tech Consultant

A three-part system for small software and web agencies: one shared product knowledge service (`task1-knowledge-brain`) consumed over HTTP by a customer support inbox assistant (`task2-inbox-agent`) and a meeting-to-scope pipeline (`task3-meeting-to-scope`), powered by Google Gemini.

## Repository Layout

- `task1-knowledge-brain/` — Python (FastAPI, SQLite + FTS5, hybrid retrieval, Gemini RAG & Vision, sitemap crawler).
- `task2-inbox-agent/` — TypeScript (strict mode, Node.js, `node:sqlite`, Gemini function-calling, 50-email dataset, 20-streak autonomy rule).
- `task3-meeting-to-scope/` — Python (FastAPI, staged transcript chunking, 5-agent scope/estimate/proposal pipeline, baseline diffing).
- `run.py` — Starts all three services together and checks `/health`.

## Prerequisites

- Python 3.12+ (`pip install -r task1-knowledge-brain/requirements.txt -r task3-meeting-to-scope/requirements.txt`)
- Node.js 22+ (`cd task2-inbox-agent && npm install`)
- A Google Gemini API key (`GEMINI_API_KEY`).

## Configuration

Copy `.env.example` to `.env` in the repo root and add your key:

```env
GEMINI_API_KEY=your_key_here
GEMINI_FAST_MODEL=gemini-3.5-flash-lite
GEMINI_MAIN_MODEL=gemini-3.1-flash-lite
```

Without `GEMINI_API_KEY`, the UIs still boot and retrieval/tests run, while live Gemini generation endpoints return an explicit configuration status.

## Run Everything (One Command)

```bash
python run.py
```

Wait for all three `/health` checks to print `[ok]`, then open:

- Knowledge Chat: http://127.0.0.1:8001
- Inbox Review: http://127.0.0.1:3000
- Scope Builder: http://127.0.0.1:8002

On first boot, Task 1 loads 10 seed articles from `task1-knowledge-brain/data/seed_articles.json` so you can test immediately. To crawl the live Brilliant Directories sitemap (start with 15 pages), click **Sync 15 Live Pages** in the Knowledge UI or run:

```bash
curl -X POST http://127.0.0.1:8001/ingestion/run \
  -H "Content-Type: application/json" \
  -H "X-API-Key: dev-local-key" \
  -d '{"mode": "incremental", "max_pages": 15, "process_images": true}'
```

## Run Tests and Evaluations

```bash
# Unit & API tests (uses deterministic LLM_MODE=mock)
pytest task1-knowledge-brain/tests -v
pytest task3-meeting-to-scope/tests -v
cd task2-inbox-agent && npm test && cd ..

# Live Gemini evaluation suites (start Task 1 on :8001 before running Tasks 2 & 3)
python task1-knowledge-brain/evaluation/run_eval.py
cd task2-inbox-agent && npm run eval && cd ..
python task3-meeting-to-scope/evaluation/run_eval.py
```
