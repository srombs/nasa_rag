# nasa-rag

A Python foundation for a retrieval-augmented generation project using NASA data.

Install the project dependencies with `uv sync`, then run the examples below
with `uv run python ...`. This ensures optional retrieval dependencies such as
`rank-bm25` are available; the system `python3` interpreter may not have them.
For the same search CLI with a shorter command, run:

```bash
uv run nasa-rag "What powers the ISS?" --top-k 3
uv run nasa-rag "What powers the ISS?" --generate-answer
```

`uv run python semantic_search.py "What powers the ISS?" --top-k 3` remains
available and accepts the same flags. Both commands use FAISS and BM25 together,
then fuse and rerank the results. Use `--faiss-search` or `--bm25-search` to
select one method. Add `--generate-answer` to generate an answer.
Installed outside the source checkout,
the command stores caches in `~/.cache/nasa_rag` and cost logs in
`~/.local/state/nasa_rag/model_costs.jsonl`.

See the [search CLI and logging reference](docs/search-cli.md) for all arguments,
pipeline output, and persistent model cost records.
The [version-1 streaming API contract](docs/web-stream-contract.md) documents
implemented live search stages, results, usage, and interruption behavior, with
[server-checked fixtures](docs/fixtures/search-stream-v1/README.md) and a
separate [frontend handoff](.scratch/rag-ui-trace/frontend-handoff.md).
The [backend ticket index](.scratch/rag-ui-trace/README.md) lists implementation
slices and their dependencies.

The search CLI reads every `.txt` file in `data/`, chunks and embeds each
file separately, and retains its filename on every `DocumentChunk` result.

Application code lives under `src/nasa_rag/`: `ingestion/` loads and chunks
documents, `retrieval/` implements the search methods, and `generation/`
creates grounded answers. Shared models, embeddings, cost logging, and search
orchestration sit directly in `src/nasa_rag/`. The root `semantic_search.py` and
`chunk_corpus.py` files remain as direct-run wrappers. Evaluation runners and
their labeled datasets remain under `eval/`.
Embeddings are cached as `cache/embeds/document_cache_100_20.json` by default,
keyed by source filename, so a previously loaded file is not embedded again.
Run `uv run python chunk_corpus.py` to create a chunk-only cache without API
calls. The default file is `cache/corpus/document_cache_100_20_no_embed.json`; its
metadata records the chunk size and overlap, and other settings produce
separate files named for their values.
Embedding requests are logged at `INFO` level with the source filename and
number of chunks sent.
`embed_texts` returns embeddings as a NumPy `float32` matrix for FAISS use.
The CLI creates an exact inner-product FAISS index from the document matrix.
Query embeddings are also converted to one-row, L2-normalized matrices.
The default FAISS index is persisted in `cache/faiss/document_100_20.index` and
reused when it matches the current document matrix.
FAISS searches the index with the normalized query matrix. The CLI prints
up to 30 results per search method, then fuses and reranks up to ten candidates.
`Retriever` owns document loading and delegates vector indexing and search
to its `FaissRetriever`, and raw token indexing to its `BM25Retriever`, which
uses `tokenize_text` and includes every word.
`generator.build_context(results)` formats retrieved chunks for
`generator.generate_answer(context, question)`, which produces a
context-grounded answer using the OpenAI Responses API and `gpt-5.6-luna`.
Chunk references use `[source.txt, chunk N]`; `generator.build_chunk_references`
returns those printable keys as a list for validation against the model answer.
Answers with unrecognized citations receive a validation warning before they
are printed.

Add `--generate-answer` to `semantic_search.py` to retrieve chunks and then
generate an answer from their combined context.

Every OpenAI embedding and Responses request writes a usage and estimated-cost
record to `logs/model_costs.jsonl`. The log includes a run ID, operation, model,
token counts, and the rates used; it never stores the prompt or model output.
The search CLI and scoring evaluation runners print a cost summary at the end,
including the retrieval calls made before answer generation. A missing usage
response or failed request is marked as unknown cost rather than free. Cached
document embeddings make no new request and add no cost to that run. Set
`NASA_RAG_COST_LOG_PATH` to write the JSONL log elsewhere. Rates are dated in
`src/nasa_rag/model_costs.py` and estimates may differ from actual OpenAI billing.

Inspect the answer-level retrieval cases in `eval/datasets/eval_100_20.json` with:

```bash
uv run python eval/run_retrieval_evaluation.py
```

Each dataset in `eval/datasets/` records the chunk size and overlap used to
label its chunk references. Scoring runners reject settings that do not match
the selected dataset. For example, use `--evaluation-file
eval/datasets/eval_200_50.json --chunk-size 200 --overlap-size 50` to score
the `200/50` dataset.

Run FAISS retrieval against those expected chunk references with:

```bash
uv run python eval/run_faiss_retrieval_evaluation.py
```

Compare multiple retrieval methods and top-K values while retrieving only once
per question for each method:

```bash
uv run python eval/run_retrieval_top_k_evaluation.py --top-k-values 1 3 5 10 30
```

That runner evaluates FAISS, BM25, and RRF by default. RRF fuses the top 30
FAISS and BM25 candidates with `rrf_k=60`, then evaluates K values `1`, `3`,
`5`, and `10`. Use `--search-method faiss`, `bm25`, `both`, or `rrf` to run a
subset. In combined mode, it rewrites each question once and supplies the same
rewritten query to both base methods.

Add `--enable-reranker` to also evaluate the model reranker over the top 10
RRF candidates. The reranker uses the original question and makes one model
call for each RRF candidate.

Compare all labeled chunk sizes in `eval/datasets/` in one run with:

```bash
uv run python eval/run_chunk_size_comparison.py
```

The runner validates that each dataset has the same questions and answerability,
rewrites each answerable question once for every chunk size, then compares
FAISS, BM25, and RRF Hit@K and mean Recall@K side by side. It loads the matching
corpus and FAISS caches for each chunk size. Add `--enable-reranker` to include
reranking; this makes one model call per candidate for each chunk size. The
final model-cost summary covers the complete comparison run.

The evaluator compares canonical `[source.txt, chunk N]` references and
reports chunk Hit@K plus macro-average chunk Recall@K. Cases with no relevant
chunks are displayed as skipped and do not affect either metric, because FAISS
always returns ranked chunks.

Both search commands accept `--chunk-size`, `--overlap-size`, and `--top-k`
(defaults: `100`, `20`, and `30`). Non-default chunk settings use their own
document and FAISS cache files under `cache/`.

Run BM25 retrieval (without an embedding request for the query) with:

```bash
uv run python semantic_search.py "What powers the ISS?" --bm25-search --top-k 3
```

BM25 retrieval returns `BM25SearchResult(score, chunk)` objects.

Compare FAISS, BM25, and reciprocal-rank-fusion rankings in one run with:

```bash
uv run python semantic_search.py "What powers the ISS?" --top-k 3
```

This prints the requested FAISS and BM25 result counts, then the top 10 RRF
results by default, followed by model-reranked RRF results.

Use FAISS alone with:

```bash
uv run nasa-rag "What powers the ISS?" --faiss-search --top-k 3
```

The former `--both-searches` argument has been removed. Hybrid search is the default.

`Retriever.search_rrf(query, top_k, rrf_k=60)` fuses FAISS and BM25 rankings
with `1 / (rrf_k + rank)` and stores the combined value in `chunk.rrf_score`.
It also stores each source rank in `chunk.faiss_rank` and `chunk.bm25_rank`.
`Reranker.rerank(query, rrf_results)` sends each query-chunk pair to the model
and returns `RerankResult(chunk, score, reason)` objects for a second-pass
ranking of RRF candidates.
`QueryRewriter().rewrite(query)` sends the original user query to the model,
using its built-in search-query rewrite instructions, and returns the rewritten
search query. FAISS, BM25, and RRF use that rewritten query; the model
reranker receives the original user query and each RRF chunk.

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
nasa-rag "What powers the ISS?"
```

## Development

```bash
pytest
ruff check .
```

```
Base eval 100/20 - Chunk size 100, overlap 20.

FAISS results
top_k | hit_at_k        | mean_recall_at_k
------|-----------------|-----------------
    1 | 11/23 (47.8%) | 24.6%
    3 | 17/23 (73.9%) | 44.9%
    5 | 18/23 (78.3%) | 54.2%

BM25 results
top_k | hit_at_k        | mean_recall_at_k
------|-----------------|-----------------
    1 |  9/23 (39.1%) | 19.3%
    3 | 12/23 (52.2%) | 28.5%
    5 | 12/23 (52.2%) | 29.6%

RRF results
top_k | hit_at_k        | mean_recall_at_k
------|-----------------|-----------------
    1 | 12/23 (52.2%) | 25.4%
    3 | 15/23 (65.2%) | 35.9%
    5 | 18/23 (78.3%) | 43.6%
   10 | 19/23 (82.6%) | 58.3%

RERANKER results
top_k | hit_at_k        | mean_recall_at_k
------|-----------------|-----------------
    1 | 16/23 (69.6%) | 34.1%
    3 | 19/23 (82.6%) | 53.8%
    5 | 19/23 (82.6%) | 57.2%
   10 | 19/23 (82.6%) | 58.3%
```

## FastAPI service and deployment

The optional web API is documented in [the API setup and usage guide](docs/web-api.md). It exposes the existing full hybrid pipeline through `GET /health`, legacy JSON `POST /ask`, and live `POST /ask/stream`. The completed implementation follows the [original FastAPI service scope](docs/fastapi-service-plan.md) plus the additive streaming contract.

To package and run the API as a container, follow [the Docker guide](docs/docker.md).
It covers building the image without credentials, runtime environment settings,
and retaining document embeddings on a persistent volume.

For private hosting, follow [the Railway dashboard deployment guide](docs/railway-deployment.md),
including CI gating, runtime variables, persistent cache checks, and recovery.

See the [rough Railway hosting budget](docs/railway-deployment.md#rough-monthly-railway-hosting-budget)
for historical pricing, resource assumptions, and monthly examples including
the Hobby plan minimum.

The [FastAPI demo tickets](.scratch/fastapi-demo/README.md) and
[Railway deployment tickets](.scratch/railway-deployment/README.md) are complete.
The user confirmed on 2026-11-06 that deployment is done and all existing work
is pushed to GitHub.
