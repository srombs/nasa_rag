import json
import logging
import sys
import types

import numpy as np
import pytest

from eval import (
    run_bm25_retrieval_evaluation,
    run_faiss_retrieval_evaluation,
    run_retrieval_evaluation,
    run_retrieval_top_k_evaluation,
)
from nasa_rag import __version__, embedder
from nasa_rag import cli as package_cli
from nasa_rag import search as semantic_search
from nasa_rag.generation import generator
from nasa_rag.ingestion import chunk_corpus, chunkers, file_loader
from nasa_rag.models import (
    BM25SearchResult,
    CorpusChunk,
    DocumentChunk,
    RerankResult,
    RetrievalPlan,
)
from nasa_rag.retrieval import (
    bm25_retriever,
    faiss_retriever,
    query_rewriter,
    reranker,
    retrieval_planner,
    retriever,
    tokenizer,
    vector_store,
)


def test_version() -> None:
    assert __version__ == "0.1.0"


def test_installed_command_delegates_to_search_cli(monkeypatch) -> None:
    called = []
    monkeypatch.setattr(package_cli, "search_main", lambda: called.append(True))

    package_cli.main()

    assert called == [True]


def test_retrieval_evaluation_loads_answer_level_cases(tmp_path) -> None:
    evaluation_path = tmp_path / "eval_100_20.json"
    cases = [
        {
            "id": "factual_001",
            "question": "What mission launched Hubble?",
            "expected_answer": "STS-31.",
            "relevant_chunks": ["[hubble.txt, chunk 50]"],
            "difficulty": "easy",
            "category": "factual",
            "expected_source_filter": None,
        }
    ]
    evaluation_path.write_text(
        json.dumps({"metadata": {"chunk_size": 100, "overlap_size": 20}, "cases": cases}),
        encoding="utf-8",
    )

    assert run_retrieval_evaluation.load_evaluation_cases(
        evaluation_path, chunk_size=100, overlap_size=20
    ) == cases


def test_retrieval_evaluation_rejects_mismatched_chunking(tmp_path) -> None:
    evaluation_path = tmp_path / "eval_100_20.json"
    evaluation_path.write_text(
        json.dumps({"metadata": {"chunk_size": 100, "overlap_size": 20}, "cases": []}),
        encoding="utf-8",
    )

    try:
        run_retrieval_evaluation.load_evaluation_cases(
            evaluation_path, chunk_size=200, overlap_size=50
        )
    except ValueError as error:
        assert "labels require chunk_size=100 and overlap_size=20" in str(error)
    else:
        raise AssertionError("Expected mismatched chunking to fail.")


def test_retrieval_evaluation_rejects_cases_with_missing_fields(tmp_path) -> None:
    evaluation_path = tmp_path / "eval_100_20.json"
    evaluation_path.write_text(
        json.dumps(
            {
                "metadata": {"chunk_size": 100, "overlap_size": 20},
                "cases": [{"id": "factual_001", "question": "Missing fields."}],
            }
        ),
        encoding="utf-8",
    )

    try:
        run_retrieval_evaluation.load_evaluation_cases(evaluation_path)
    except ValueError as error:
        assert str(error) == (
            "Each retrieval evaluation case must contain the required fields."
        )
    else:
        raise AssertionError("Expected a malformed evaluation case to fail.")


def test_chunk_reference_uses_the_evaluation_reference_format() -> None:
    chunk = DocumentChunk("iss.txt", 248, "ISS research", [1.0])

    assert (
        run_faiss_retrieval_evaluation.chunk_reference(chunk)
        == "[iss.txt, chunk 248]"
    )
    assert (
        run_faiss_retrieval_evaluation.normalize_chunk_reference(
            " [ iss.txt , chunk 0248 ] "
        )
        == "[iss.txt, chunk 248]"
    )


def test_retrieval_metrics_calculate_hit_and_recall_at_k() -> None:
    retrieved = ["[iss.txt, chunk 1]", "[hubble.txt, chunk 2]"]
    relevant = ["[iss.txt, chunk 1]", "[iss.txt, chunk 3]"]

    assert run_faiss_retrieval_evaluation.hit_at_k(retrieved, relevant, k=1) == 1.0
    assert run_faiss_retrieval_evaluation.recall_at_k(retrieved, relevant, k=1) == 0.5
    assert run_faiss_retrieval_evaluation.recall_at_k(retrieved, [], k=1) == 0.0


def test_faiss_evaluation_compares_normalized_chunk_references(
    monkeypatch, capsys
) -> None:
    cases = [
        {
            "id": "hit",
            "question": "Find the ISS fact.",
            "expected_answer": "ISS fact.",
            "relevant_chunks": [" [ iss.txt , chunk 1 ] "],
            "difficulty": "easy",
            "category": "factual",
            "expected_source_filter": None,
        },
        {
            "id": "miss",
            "question": "Find the Hubble fact.",
            "expected_answer": "Hubble fact.",
            "relevant_chunks": ["[hubble.txt, chunk 2]"],
            "difficulty": "easy",
            "category": "factual",
            "expected_source_filter": None,
        },
        {
            "id": "unanswerable",
            "question": "Find an absent fact.",
            "expected_answer": None,
            "relevant_chunks": [],
            "difficulty": "hard",
            "category": "unanswerable",
            "expected_source_filter": None,
        },
    ]
    result_by_question = {
        "Find the ISS fact.": [DocumentChunk("iss.txt", 1, "ISS fact", [1.0])],
        "Find the Hubble fact.": [DocumentChunk("iss.txt", 1, "ISS fact", [1.0])],
    }

    def fake_search(question, _retriever, top_k):
        return result_by_question[question][:top_k]

    monkeypatch.setattr(
        run_faiss_retrieval_evaluation.semantic_search,
        "run_embedded_search",
        fake_search,
    )

    metrics = run_faiss_retrieval_evaluation.evaluate_faiss_retrieval(
        cases, retriever=object(), top_k=1
    )

    assert metrics.hit_at_k == 0.5
    assert metrics.recall_at_k == 0.5
    assert metrics.hit_fraction == "1/2"
    output = capsys.readouterr().out
    assert "Expected chunks: [iss.txt, chunk 1]" in output
    assert "[FAISS] Retrieving top 1 for 2 answerable cases." in output
    assert "[FAISS] 1/2 | hit | Find the ISS fact." in output
    assert "Matching chunks: [iss.txt, chunk 1]" in output
    assert "Result: SKIP (no relevant chunks)" in output
    assert "Chunk Hit@1: 1/2" in output
    assert "Mean Chunk Recall@1: 50.0%" in output


def test_faiss_top_k_evaluation_reuses_the_maximum_rankings(monkeypatch) -> None:
    cases = [
        {
            "id": "retrieval_case",
            "question": "Find the ISS fact.",
            "expected_answer": "ISS fact.",
            "relevant_chunks": ["[iss.txt, chunk 1]", "[iss.txt, chunk 2]"],
            "difficulty": "easy",
            "category": "factual",
            "expected_source_filter": None,
        }
    ]
    calls = []

    def fake_retrieve(_cases, _retriever, top_k):
        calls.append(top_k)
        return {"retrieval_case": ["[iss.txt, chunk 1]", "[iss.txt, chunk 2]"]}

    monkeypatch.setattr(
        run_retrieval_top_k_evaluation, "retrieve_faiss_references", fake_retrieve
    )

    results = run_retrieval_top_k_evaluation.run_top_k_evaluation(
        cases, retriever=object(), top_k_values=[1, 2]
    )

    assert calls == [2]
    assert [result.top_k for result in results] == [1, 2]
    assert results[0].metrics.hit_at_k == 1.0
    assert results[0].metrics.hit_fraction == "1/1"
    assert results[0].metrics.recall_at_k == 0.5
    assert results[1].metrics.recall_at_k == 1.0


def test_combined_top_k_retrieval_rewrites_each_question_once(monkeypatch) -> None:
    cases = [
        {
            "id": "retrieval_case",
            "question": "Find the ISS fact.",
            "expected_answer": "ISS fact.",
            "relevant_chunks": ["[iss.txt, chunk 1]"],
            "difficulty": "easy",
            "category": "factual",
            "expected_source_filter": None,
        }
    ]

    class SharedQueryRetriever:
        def __init__(self) -> None:
            self.rewrite_calls = []

        def rewrite_query(self, query):
            self.rewrite_calls.append(query)
            return "ISS research"

    retriever_instance = SharedQueryRetriever()
    faiss_search_queries = []
    bm25_search_queries = []

    def fake_faiss_search(_query, _retriever, top_k, search_query=None):
        faiss_search_queries.append(search_query)
        return [DocumentChunk("iss.txt", 1, "ISS fact", [1.0])][:top_k]

    def fake_bm25_search(_query, _retriever, top_k, search_query=None):
        bm25_search_queries.append(search_query)
        return [
            BM25SearchResult(
                score=1.0,
                chunk=DocumentChunk("iss.txt", 1, "ISS fact", [1.0]),
            )
        ][:top_k]

    monkeypatch.setattr(
        run_retrieval_top_k_evaluation.semantic_search,
        "run_embedded_search",
        fake_faiss_search,
    )
    monkeypatch.setattr(
        run_retrieval_top_k_evaluation.semantic_search,
        "run_bm25_search",
        fake_bm25_search,
    )

    faiss_references, bm25_references = (
        run_retrieval_top_k_evaluation.retrieve_both_references(
            cases, retriever_instance, top_k=1
        )
    )

    assert retriever_instance.rewrite_calls == ["Find the ISS fact."]
    assert faiss_search_queries == ["ISS research"]
    assert bm25_search_queries == ["ISS research"]
    assert faiss_references == {"retrieval_case": ["[iss.txt, chunk 1]"]}
    assert bm25_references == {"retrieval_case": ["[iss.txt, chunk 1]"]}


def test_rrf_reference_fusion_rewards_references_found_by_both_methods() -> None:
    results = run_retrieval_top_k_evaluation.fuse_rrf_references(
        ["[iss.txt, chunk 1]", "[iss.txt, chunk 2]"],
        ["[iss.txt, chunk 2]", "[hubble.txt, chunk 1]"],
        top_k=3,
        rrf_k=60,
    )

    assert results == [
        "[iss.txt, chunk 2]",
        "[iss.txt, chunk 1]",
        "[hubble.txt, chunk 1]",
    ]


def test_rrf_miss_output_includes_only_cases_without_a_matching_chunk(capsys) -> None:
    cases = [
        {
            "id": "hit",
            "question": "Find ISS.",
            "expected_answer": "ISS.",
            "relevant_chunks": ["[iss.txt, chunk 1]"],
            "difficulty": "easy",
            "category": "factual",
            "expected_source_filter": None,
        },
        {
            "id": "miss",
            "question": "Find Hubble.",
            "expected_answer": "Hubble.",
            "relevant_chunks": ["[hubble.txt, chunk 2]"],
            "difficulty": "easy",
            "category": "factual",
            "expected_source_filter": None,
        },
    ]

    run_retrieval_top_k_evaluation.print_retrieval_misses(
        cases,
        {
            "hit": ["[iss.txt, chunk 1]"],
            "miss": ["[iss.txt, chunk 1]"],
        },
        {
            "hit": ["[iss.txt, chunk 1]"],
            "miss": ["[iss.txt, chunk 1]", "[hubble.txt, chunk 2]"],
        },
        {
            "hit": ["[iss.txt, chunk 1]"],
            "miss": ["[hubble.txt, chunk 2]", "[iss.txt, chunk 1]"],
        },
        top_k=1,
        search_name="RRF",
    )

    output = capsys.readouterr().out
    assert "[RRF] Misses at K=1: 1" in output
    assert "ID: miss" in output
    assert "Question: Find Hubble." in output
    assert "RRF rank 1 | FAISS rank 1 | BM25 rank 2 | [iss.txt, chunk 1]" in output
    assert "FAISS rank 2 | BM25 rank 1 | [hubble.txt, chunk 2]" in output
    assert "ID: hit" not in output


def test_reranker_evaluation_uses_original_questions_and_rrf_candidates(capsys) -> None:
    case = {
        "id": "reranker_case",
        "question": "Which chunk answers the question?",
        "expected_answer": "The second chunk.",
        "relevant_chunks": ["[iss.txt, chunk 1]"],
        "difficulty": "easy",
        "category": "factual",
        "expected_source_filter": None,
    }
    first_chunk = DocumentChunk("iss.txt", 0, "First", [1.0])
    second_chunk = DocumentChunk("iss.txt", 1, "Second", [1.0])

    class FakeRerankerRetriever:
        document_chunks = [first_chunk, second_chunk]

        def rerank_rrf_results(self, question, chunks):
            assert question == case["question"]
            assert chunks == [first_chunk, second_chunk]
            return [
                RerankResult(second_chunk, 0.9, "Direct answer."),
                RerankResult(first_chunk, 0.1, "Less relevant."),
            ]

    reranked_references, reranked_results = (
        run_retrieval_top_k_evaluation.rerank_rrf_references(
        [case],
        FakeRerankerRetriever(),
        {"reranker_case": ["[iss.txt, chunk 0]", "[iss.txt, chunk 1]"]},
        top_k=2,
        )
    )

    assert reranked_references == {
        "reranker_case": ["[iss.txt, chunk 1]", "[iss.txt, chunk 0]"]
    }
    assert reranked_results["reranker_case"][0].score == 0.9
    assert "[RERANKER] Reranking top 2 RRF candidates" in capsys.readouterr().out


def test_reranker_miss_output_explains_when_rrf_found_the_expected_chunk(capsys) -> None:
    case = {
        "id": "reranker_miss",
        "question": "Which chunk answers the question?",
        "expected_answer": "The second chunk.",
        "relevant_chunks": ["[iss.txt, chunk 1]"],
        "difficulty": "easy",
        "category": "factual",
        "expected_source_filter": None,
    }
    first_chunk = DocumentChunk("iss.txt", 0, "First", [1.0])
    second_chunk = DocumentChunk("iss.txt", 1, "Second", [1.0])

    run_retrieval_top_k_evaluation.print_reranker_misses(
        [case],
        {"reranker_miss": ["[iss.txt, chunk 0]", "[iss.txt, chunk 1]"]},
        {
            "reranker_miss": [
                RerankResult(first_chunk, 0.95, "Incorrectly preferred."),
                RerankResult(second_chunk, 0.80, "Expected chunk."),
            ]
        },
        rrf_hit_k=10,
    )

    output = capsys.readouterr().out
    assert "[RERANKER] Misses at Hit@1 where RRF Hit@10 succeeds: 1" in output
    assert "1 | [iss.txt, chunk 0]" in output
    assert "1 | score 0.95 | Incorrectly preferred. | [iss.txt, chunk 0]" in output
    assert "[iss.txt, chunk 1]: RRF rank 2 -> Rerank rank 2" in output


def test_bm25_evaluation_compares_bm25_chunk_references(monkeypatch, capsys) -> None:
    cases = [
        {
            "id": "bm25_case",
            "question": "Find the ISS fact.",
            "expected_answer": "ISS fact.",
            "relevant_chunks": ["[iss.txt, chunk 1]"],
            "difficulty": "easy",
            "category": "factual",
            "expected_source_filter": None,
        }
    ]
    bm25_results = [
        BM25SearchResult(
            score=3.0,
            chunk=DocumentChunk("iss.txt", 1, "ISS fact", [1.0]),
        )
    ]

    monkeypatch.setattr(
        run_bm25_retrieval_evaluation.semantic_search,
        "run_bm25_search",
        lambda _question, _retriever, top_k: bm25_results[:top_k],
    )

    metrics = run_bm25_retrieval_evaluation.evaluate_bm25_retrieval(
        cases, retriever=object(), top_k=1
    )

    assert metrics.hit_at_k == 1.0
    assert metrics.recall_at_k == 1.0
    assert "[BM25] Retrieving top 1 for 1 answerable cases." in capsys.readouterr().out


def test_chunk_text_creates_overlapping_word_chunks() -> None:
    chunks = chunkers.chunk_text(
        "one two three four five", chunk_size=3, overlap_size=1
    )

    assert chunks == ["one two three", "three four five"]


def test_chunk_text_rejects_invalid_chunk_settings() -> None:
    invalid_settings = [
        (0, 0),
        (-1, 0),
        (3, -1),
        (3, 3),
        (3, 4),
    ]

    for chunk_size, overlap_size in invalid_settings:
        try:
            chunkers.chunk_text("one two three", chunk_size, overlap_size)
        except ValueError:
            continue
        raise AssertionError("Expected invalid chunk settings to be rejected.")


def test_tokenize_text_returns_all_words_and_preserves_duplicates() -> None:
    assert tokenizer.tokenize_text("What is the power of the ISS, ISS?") == [
        "what",
        "is",
        "the",
        "power",
        "of",
        "the",
        "iss",
        "iss",
    ]


def test_bm25_retriever_tokenizes_every_document_chunk_word() -> None:
    chunks = [DocumentChunk("iss.txt", 0, "The ISS is in orbit.", [1.0])]
    bm25 = bm25_retriever.BM25Retriever()

    bm25.load(chunks)

    assert bm25.document_chunks == chunks
    assert bm25.tokenized_documents == [["the", "iss", "is", "in", "orbit"]]
    assert bm25.index is not None


def test_bm25_retriever_scores_a_tokenized_query() -> None:
    chunks = [
        DocumentChunk("iss.txt", 0, "ISS orbit research.", [1.0]),
        DocumentChunk("hubble.txt", 1, "Hubble telescope.", [1.0]),
        DocumentChunk("mars.txt", 2, "Mars rover mission.", [1.0]),
    ]
    bm25 = bm25_retriever.BM25Retriever()
    bm25.load(chunks)

    results = bm25.search(["iss", "research"], top_k=1)

    assert results[0].chunk == chunks[0]
    assert results[0].score > 0


def test_bm25_retriever_filters_results_by_source_file() -> None:
    chunks = [
        DocumentChunk("iss.txt", 0, "ISS orbit research.", [1.0]),
        DocumentChunk("hubble.txt", 1, "ISS telescope research.", [1.0]),
        DocumentChunk("iss.txt", 2, "ISS crew research.", [1.0]),
    ]
    bm25 = bm25_retriever.BM25Retriever()
    bm25.load(chunks)

    results = bm25.search(
        ["iss", "research"], top_k=2, source_file_filter="iss.txt"
    )

    assert [result.chunk for result in results] == [chunks[0], chunks[2]]


def test_bm25_retriever_returns_no_results_when_source_file_does_not_match() -> None:
    chunks = [DocumentChunk("iss.txt", 0, "ISS orbit research.", [1.0])]
    bm25 = bm25_retriever.BM25Retriever()
    bm25.load(chunks)

    assert bm25.search(["iss"], top_k=1, source_file_filter="hubble.txt") == []


def test_faiss_source_filter_doubles_the_candidate_count(tmp_path) -> None:
    chunks = [
        DocumentChunk("hubble.txt", 0, "Hubble.", [1.0, 0.0]),
        DocumentChunk("iss.txt", 1, "ISS power.", [0.9, 0.1]),
        DocumentChunk("hubble.txt", 2, "Telescope.", [0.8, 0.2]),
        DocumentChunk("iss.txt", 3, "ISS crew.", [0.7, 0.3]),
    ]
    received = {}

    class SearchIndex:
        d = 2
        ntotal = len(chunks)

        def search(self, _query_matrix, top_k):
            received["top_k"] = top_k
            return (
                np.array([[1.0, 0.9, 0.8, 0.7]], dtype=np.float32),
                np.array([[0, 1, 2, 3]], dtype=np.int64),
            )

    faiss_search = faiss_retriever.FaissRetriever(tmp_path / "document.index")
    faiss_search.document_chunks = chunks
    faiss_search.index = SearchIndex()

    results = faiss_search.search(
        [1.0, 0.0], top_k=2, source_file_filter="iss.txt"
    )

    assert received["top_k"] == 4
    assert results == [chunks[1], chunks[3]]


def test_retriever_loads_faiss_and_bm25(monkeypatch, tmp_path) -> None:
    chunks = [
        DocumentChunk("iss.txt", 248, "ISS crews study Mars.", [1.0, 0.0]),
        DocumentChunk("hubble.txt", 3, "Hubble observes galaxies.", [0.0, 1.0]),
    ]
    monkeypatch.setattr(
        retriever, "load_and_embed_directory", lambda *_args, **_kwargs: chunks
    )

    generic_retriever = retriever.Retriever(
        tmp_path, cache_directory=tmp_path / "cache"
    )
    generic_retriever.load()

    assert generic_retriever.document_chunks == chunks
    assert generic_retriever.faiss_retriever.index is not None
    assert generic_retriever.faiss_retriever.index.ntotal == len(chunks)
    assert generic_retriever.bm25_retriever.index is not None


def test_retriever_rejects_a_source_file_filter_that_is_not_loaded(tmp_path) -> None:
    generic_retriever = retriever.Retriever(tmp_path)
    generic_retriever.document_chunks = [
        DocumentChunk("iss.txt", 0, "ISS research.", [1.0])
    ]

    try:
        generic_retriever.validate_source_file_filter("fake_source.txt")
    except ValueError as error:
        assert str(error) == (
            "Source file filter 'fake_source.txt' does not match a loaded source "
            "file."
        )
    else:
        raise AssertionError("Expected an unknown source file filter to fail.")


def test_retriever_search_bm25_tokenizes_the_query(monkeypatch, tmp_path) -> None:
    chunks = [
        DocumentChunk("iss.txt", 0, "ISS orbit research.", [1.0, 0.0]),
        DocumentChunk("hubble.txt", 1, "Hubble telescope.", [0.0, 1.0]),
        DocumentChunk("mars.txt", 2, "Mars rover mission.", [0.5, 0.5]),
    ]
    monkeypatch.setattr(
        retriever, "load_and_embed_directory", lambda *_args, **_kwargs: chunks
    )
    generic_retriever = retriever.Retriever(
        tmp_path, cache_directory=tmp_path / "cache"
    )
    generic_retriever.load()
    monkeypatch.setattr(generic_retriever.query_rewriter, "rewrite", lambda query: query)

    results = generic_retriever.search_bm25("What ISS research?", top_k=1)

    assert results[0].chunk == chunks[0]
    assert results[0].score > 0


def test_retriever_search_bm25_passes_every_query_word(monkeypatch, tmp_path) -> None:
    chunks = [DocumentChunk("iss.txt", 0, "ISS orbit research.", [1.0, 0.0])]
    monkeypatch.setattr(
        retriever, "load_and_embed_directory", lambda *_args, **_kwargs: chunks
    )
    generic_retriever = retriever.Retriever(
        tmp_path, cache_directory=tmp_path / "cache"
    )
    generic_retriever.load()
    received = {}

    def capture_search(tokens, top_k, source_file_filter=None):
        received["tokens"] = tokens
        received["top_k"] = top_k
        received["source_file_filter"] = source_file_filter
        return []

    monkeypatch.setattr(generic_retriever.bm25_retriever, "search", capture_search)
    monkeypatch.setattr(
        generic_retriever.query_rewriter,
        "rewrite",
        lambda _query: "ISS electrical power",
    )

    generic_retriever.search_bm25(
        "What is the ISS?", top_k=1, source_file_filter="iss.txt"
    )

    assert received == {
        "tokens": ["iss", "electrical", "power"],
        "top_k": 1,
        "source_file_filter": "iss.txt",
    }


def test_retriever_search_rrf_fuses_faiss_and_bm25_rankings(monkeypatch, tmp_path) -> None:
    chunks = [
        DocumentChunk("a.txt", 0, "first", [1.0, 0.0]),
        DocumentChunk("b.txt", 1, "second", [0.0, 1.0]),
        DocumentChunk("c.txt", 2, "third", [0.5, 0.5]),
    ]
    monkeypatch.setattr(
        retriever, "load_and_embed_directory", lambda *_args, **_kwargs: chunks
    )
    monkeypatch.setattr(retriever, "embed_query", lambda _query: [1.0, 0.0])
    generic_retriever = retriever.Retriever(
        tmp_path, cache_directory=tmp_path / "cache"
    )
    generic_retriever.load()
    monkeypatch.setattr(generic_retriever.query_rewriter, "rewrite", lambda query: query)
    monkeypatch.setattr(
        generic_retriever.faiss_retriever,
        "search",
        lambda _embedding, top_k, source_file_filter=None: chunks[:top_k],
    )
    monkeypatch.setattr(
        generic_retriever.bm25_retriever,
        "search",
        lambda _tokens, top_k, source_file_filter=None: [
            BM25SearchResult(1.0, chunks[1]),
            BM25SearchResult(1.0, chunks[2]),
            BM25SearchResult(1.0, chunks[0]),
        ][:top_k],
    )

    results = generic_retriever.search_rrf("ISS research", top_k=3, rrf_k=1)

    assert results == [chunks[1], chunks[0], chunks[2]]
    assert round(chunks[0].rrf_score, 4) == 0.75
    assert round(chunks[1].rrf_score, 4) == 0.8333
    assert round(chunks[2].rrf_score, 4) == 0.5833
    assert (chunks[0].faiss_rank, chunks[0].bm25_rank) == (1, 3)
    assert (chunks[1].faiss_rank, chunks[1].bm25_rank) == (2, 1)
    assert (chunks[2].faiss_rank, chunks[2].bm25_rank) == (3, 2)


def test_retriever_uses_planned_query_for_rrf_and_original_query_for_reranking(
    monkeypatch, tmp_path
) -> None:
    chunks = [
        DocumentChunk("iss.txt", 0, "ISS power.", [1.0, 0.0]),
        DocumentChunk("iss.txt", 1, "ISS crew.", [0.0, 1.0]),
    ]
    generic_retriever = retriever.Retriever(tmp_path)
    generic_retriever.document_chunks = chunks
    received = {}

    def rewrite(_query):
        raise AssertionError("The planned query should not be rewritten again.")

    def embed(query):
        received["faiss_query"] = query
        return [1.0, 0.0]

    def bm25_search(tokens, top_k, source_file_filter=None):
        received["bm25_tokens"] = tokens
        received["bm25_source_file_filter"] = source_file_filter
        return [BM25SearchResult(1.0, chunk) for chunk in chunks[:top_k]]

    def rerank(original_query, rrf_results):
        received["rerank_query"] = original_query
        return [RerankResult(rrf_results[0], 1.0, "Directly relevant.")]

    monkeypatch.setattr(generic_retriever.query_rewriter, "rewrite", rewrite)
    monkeypatch.setattr(retriever, "embed_query", embed)
    monkeypatch.setattr(
        generic_retriever.faiss_retriever,
        "search",
        lambda _embedding, top_k, source_file_filter=None: chunks[:top_k],
    )
    monkeypatch.setattr(generic_retriever.bm25_retriever, "search", bm25_search)
    monkeypatch.setattr(generic_retriever, "rerank_rrf_results", rerank)

    results = generic_retriever.search_faiss_bm25_rrf_and_rerank(
        "What powers the ISS?",
        top_k=2,
        rrf_top_k=2,
        search_query="ISS electrical power",
    )

    assert received == {
        "faiss_query": "ISS electrical power",
        "bm25_tokens": ["iss", "electrical", "power"],
        "bm25_source_file_filter": None,
        "rerank_query": "What powers the ISS?",
    }
    assert results[-1] == "ISS electrical power"


def test_reranker_reranks_rrf_results_without_logging_input_text(caplog) -> None:
    rrf_results = [
        DocumentChunk("iss.txt", 0, "ISS power systems.", [1.0], rrf_score=0.02),
        DocumentChunk("hubble.txt", 1, "Hubble telescope.", [1.0], rrf_score=0.03),
    ]

    requests = []

    def create_response(**kwargs):
        requests.append(kwargs)
        output_text = (
            '{"score": 1.0, "reason": "The chunk directly discusses ISS power."}'
            if "ISS power systems." in kwargs["input"]
            else '{"score": 0.0, "reason": "The chunk is about Hubble."}'
        )
        return types.SimpleNamespace(output_text=output_text)

    client = types.SimpleNamespace(
        responses=types.SimpleNamespace(create=create_response)
    )
    caplog.set_level(logging.INFO, logger=reranker.__name__)
    results = reranker.Reranker(client=client).rerank("ISS power", rrf_results)

    assert results == [
        RerankResult(
            chunk=rrf_results[0],
            score=1.0,
            reason="The chunk directly discusses ISS power.",
        ),
        RerankResult(
            chunk=rrf_results[1],
            score=0.0,
            reason="The chunk is about Hubble.",
        ),
    ]
    assert len(requests) == 2
    assert requests[0]["model"] == reranker.RERANK_MODEL
    assert requests[0]["instructions"] == reranker.RERANK_INSTRUCTIONS
    assert requests[0]["input"] == "Query:\nISS power\n\nChunk:\nISS power systems."
    assert "Sending reranking request" in caplog.text
    assert "ISS power systems." not in caplog.text


def test_query_rewriter_sends_the_user_query_to_the_model() -> None:
    request = {}

    def create_response(**kwargs):
        request.update(kwargs)
        return types.SimpleNamespace(output_text="ISS electrical power system")

    client = types.SimpleNamespace(
        responses=types.SimpleNamespace(create=create_response)
    )
    rewriter = query_rewriter.QueryRewriter(client=client)

    rewritten_query = rewriter.rewrite("What powers the ISS?")

    assert rewritten_query == "ISS electrical power system"
    assert request == {
        "model": query_rewriter.QUERY_REWRITE_MODEL,
        "instructions": query_rewriter.QUERY_REWRITE_INSTRUCTIONS,
        "input": "What powers the ISS?",
    }


def test_query_rewriter_rejects_empty_query() -> None:
    rewriter = query_rewriter.QueryRewriter()
    try:
        rewriter.rewrite("   ")
    except ValueError as error:
        assert str(error) == "Query text cannot be empty."
    else:
        raise AssertionError("Expected an empty query to be rejected.")


def test_retrieval_planner_returns_a_valid_retrieval_plan() -> None:
    request = {}

    def create_response(**kwargs):
        request.update(kwargs)
        return types.SimpleNamespace(
            output_text=(
                '{"search_query":"Hubble telescope instruments",'
                '"source_file_filter":"hubble.txt"}'
            )
        )

    client = types.SimpleNamespace(
        responses=types.SimpleNamespace(create=create_response)
    )
    planner = retrieval_planner.RetrievalPlanner(client=client)

    plan = planner.infer("How many instruments does Hubble have?")

    assert plan == RetrievalPlan("Hubble telescope instruments", "hubble.txt")
    assert request == {
        "model": retrieval_planner.RETRIEVAL_PLANNER_MODEL,
        "instructions": retrieval_planner.RETRIEVAL_PLANNER_INSTRUCTIONS,
        "input": "How many instruments does Hubble have?",
        "text": {"format": retrieval_planner.RETRIEVAL_PLANNER_RESPONSE_FORMAT},
    }


def test_retrieval_planner_rejects_an_invalid_search_query() -> None:
    client = types.SimpleNamespace(
        responses=types.SimpleNamespace(
            create=lambda **_kwargs: types.SimpleNamespace(
                output_text=(
                    '{"search_query":"", "source_file_filter":null}'
                )
            )
        )
    )
    planner = retrieval_planner.RetrievalPlanner(client=client)

    try:
        planner.infer("How many instruments?")
    except retrieval_planner.RetrievalPlanningError as error:
        assert str(error) == (
            "The retrieval-plan API returned an invalid search query."
        )
    else:
        raise AssertionError("Expected an invalid search query to fail.")


def test_retriever_delegates_rrf_results_to_the_reranker(monkeypatch, tmp_path) -> None:
    generic_retriever = retriever.Retriever(tmp_path)
    rrf_results = [DocumentChunk("iss.txt", 0, "ISS power.", [1.0])]
    expected = [RerankResult(rrf_results[0], 1.0, "Matched query tokens: iss.")]
    monkeypatch.setattr(generic_retriever.reranker, "rerank", lambda *_args: expected)

    assert generic_retriever.rerank_rrf_results("ISS", rrf_results) == expected


def test_retriever_reranks_after_building_rrf_results(monkeypatch, tmp_path) -> None:
    generic_retriever = retriever.Retriever(tmp_path)
    faiss_results = [DocumentChunk("iss.txt", 0, "FAISS", [1.0])]
    bm25_results = [BM25SearchResult(1.0, DocumentChunk("iss.txt", 1, "BM25", [1.0]))]
    rrf_results = [DocumentChunk("iss.txt", 2, "RRF", [1.0])]
    rerank_results = [RerankResult(rrf_results[0], 1.0, "Directly relevant.")]
    monkeypatch.setattr(
        generic_retriever,
        "search_faiss_bm25_and_rrf",
        lambda *_args, **_kwargs: (faiss_results, bm25_results, rrf_results),
    )
    monkeypatch.setattr(
        generic_retriever.query_rewriter, "rewrite", lambda _query: "rewritten ISS"
    )
    monkeypatch.setattr(
        generic_retriever,
        "rerank_rrf_results",
        lambda _query, results: rerank_results if results == rrf_results else [],
    )

    results = generic_retriever.search_faiss_bm25_rrf_and_rerank(
        "ISS", top_k=1
    )

    assert results == (
        faiss_results,
        bm25_results,
        rrf_results,
        rerank_results,
        "rewritten ISS",
    )


def test_load_and_embed_directory_caches_each_text_file(monkeypatch, tmp_path) -> None:
    (tmp_path / "b.txt").write_text("four five", encoding="utf-8")
    (tmp_path / "a.txt").write_text("one two three", encoding="utf-8")
    (tmp_path / "ignore.md").write_text("not a source", encoding="utf-8")

    embedded_inputs: list[tuple[list[str], str]] = []

    def fake_embed_documents(texts, source):
        text_list = list(texts)
        embedded_inputs.append((text_list, source))
        return [
            DocumentChunk(source, index, text, [float(index)])
            for index, text in enumerate(text_list)
        ]

    monkeypatch.setattr(file_loader, "embed_documents", fake_embed_documents)

    cache_path = tmp_path / "cache" / file_loader.document_cache_file_name(2, 0)
    chunks = file_loader.load_and_embed_directory(
        tmp_path, chunk_size=2, overlap_size=0, cache_path=cache_path
    )

    assert embedded_inputs == [
        (["one two", "three"], "a.txt"),
        (["four five"], "b.txt"),
    ]
    assert [(chunk.source, chunk.chunk_index, chunk.text) for chunk in chunks] == [
        ("a.txt", 0, "one two"),
        ("a.txt", 1, "three"),
        ("b.txt", 0, "four five"),
    ]

    assert json.loads(cache_path.read_text(encoding="utf-8")) == {
        "documents": {
            "a.txt": [
                {
                    "source": "a.txt",
                    "chunk_index": 0,
                    "text": "one two",
                    "embed": [0.0],
                },
                {
                    "source": "a.txt",
                    "chunk_index": 1,
                    "text": "three",
                    "embed": [1.0],
                },
            ],
            "b.txt": [
                {
                    "source": "b.txt",
                    "chunk_index": 0,
                    "text": "four five",
                    "embed": [0.0],
                }
            ],
        }
    }

    cached_chunks = file_loader.load_and_embed_directory(
        tmp_path, chunk_size=2, overlap_size=0, cache_path=cache_path
    )

    assert embedded_inputs == [
        (["one two", "three"], "a.txt"),
        (["four five"], "b.txt"),
    ]
    assert cached_chunks == chunks


def test_load_and_chunk_directory_caches_unembedded_chunks(tmp_path) -> None:
    (tmp_path / "b.txt").write_text("four five", encoding="utf-8")
    (tmp_path / "a.txt").write_text("one two three", encoding="utf-8")

    cache_path = tmp_path / "cache" / file_loader.no_embed_cache_file_name(2, 0)
    chunks = file_loader.load_and_chunk_directory(
        tmp_path, chunk_size=2, overlap_size=0, cache_path=cache_path
    )

    assert chunks == [
        CorpusChunk("a.txt", 0, "one two"),
        CorpusChunk("a.txt", 1, "three"),
        CorpusChunk("b.txt", 0, "four five"),
    ]
    assert json.loads(cache_path.read_text(encoding="utf-8")) == {
        "metadata": {"chunk_size": 2, "overlap_size": 0},
        "documents": {
            "a.txt": [
                {"source": "a.txt", "chunk_index": 0, "text": "one two"},
                {"source": "a.txt", "chunk_index": 1, "text": "three"},
            ],
            "b.txt": [
                {"source": "b.txt", "chunk_index": 0, "text": "four five"}
            ],
        }
    }

    assert file_loader.load_and_chunk_directory(
        tmp_path, chunk_size=2, overlap_size=0, cache_path=cache_path
    ) == chunks


def test_load_and_chunk_directory_rejects_mismatched_cache_settings(tmp_path) -> None:
    (tmp_path / "a.txt").write_text("one two three", encoding="utf-8")
    cache_path = tmp_path / "cache" / file_loader.no_embed_cache_file_name(2, 0)
    file_loader.load_and_chunk_directory(
        tmp_path, chunk_size=2, overlap_size=0, cache_path=cache_path
    )

    try:
        file_loader.load_and_chunk_directory(
            tmp_path, chunk_size=3, overlap_size=1, cache_path=cache_path
        )
    except ValueError as error:
        assert "uses chunk_size=2 and overlap_size=0" in str(error)
    else:
        raise AssertionError("Expected mismatched cache settings to fail.")


def test_load_and_chunk_directory_uses_corpus_cache_directory(tmp_path) -> None:
    data_directory = tmp_path / "data"
    data_directory.mkdir()
    (data_directory / "a.txt").write_text("one two three", encoding="utf-8")

    file_loader.load_and_chunk_directory(data_directory, chunk_size=2, overlap_size=0)

    cache_path = tmp_path / "cache" / "corpus" / "document_cache_2_0_no_embed.json"
    assert cache_path.exists()
    assert json.loads(cache_path.read_text(encoding="utf-8"))["metadata"] == {
        "chunk_size": 2,
        "overlap_size": 0,
    }


def test_no_embed_cache_file_name_includes_the_no_embed_suffix() -> None:
    assert chunk_corpus.no_embed_cache_file_name(100, 20) == (
        "document_cache_100_20_no_embed.json"
    )
    assert chunk_corpus.no_embed_cache_file_name(200, 50) == (
        "document_cache_200_50_no_embed.json"
    )


def test_print_ranked_chunks_uses_top_k(capsys) -> None:
    chunks = [
        DocumentChunk("a.txt", 0, "first", [1.0], similarity=0.9),
        DocumentChunk("b.txt", 0, "second", [1.0], similarity=0.8),
    ]

    semantic_search.print_ranked_chunks(chunks, top_k=1)

    assert capsys.readouterr().out == "0.9000 | [a.txt, chunk 0]\n"


def test_search_uses_the_current_document_retriever(monkeypatch, capsys) -> None:
    loaded_retriever = object()
    chunk = DocumentChunk("iss.txt", 2, "ISS power", [1.0], similarity=0.9)
    monkeypatch.setattr(semantic_search, "load_retriever", lambda: loaded_retriever)

    def fake_search(query, retriever_instance, top_k):
        assert query == "What powers the ISS?"
        assert retriever_instance is loaded_retriever
        assert top_k == semantic_search.TOP_RESULTS
        return [chunk]

    monkeypatch.setattr(semantic_search, "run_embedded_search", fake_search)

    assert semantic_search.search("What powers the ISS?") == [("ISS power", 0.9)]
    assert capsys.readouterr().out == "0.9000 | [iss.txt, chunk 2]\n"


def test_run_bm25_search_delegates_to_the_retriever() -> None:
    class BM25Retriever:
        def search_bm25(self, query, top_k, source_file_filter):
            assert query == "ISS research"
            assert top_k == 2
            assert source_file_filter == "iss.txt"
            return [
                BM25SearchResult(
                    score=1.0,
                    chunk=DocumentChunk("iss.txt", 0, "ISS research.", [1.0]),
                )
            ]

    results = semantic_search.run_bm25_search(
        "ISS research", BM25Retriever(), top_k=2, source_file_filter="iss.txt"
    )

    assert [(result.chunk.source, result.chunk.chunk_index) for result in results] == [
        ("iss.txt", 0)
    ]


def test_print_bm25_results_uses_the_result_object(capsys) -> None:
    results = [
        BM25SearchResult(
            score=2.5,
            chunk=DocumentChunk("iss.txt", 0, "ISS research.", [1.0]),
        )
    ]

    semantic_search.print_bm25_results(results)

    assert capsys.readouterr().out == "2.5000 | [iss.txt, chunk 0]\n"


def test_print_rrf_results_includes_source_rankings(capsys) -> None:
    chunk = DocumentChunk(
        "iss.txt",
        0,
        "ISS research.",
        [1.0],
        rrf_score=0.03,
        faiss_rank=1,
        bm25_rank=2,
    )

    semantic_search.print_rrf_results([chunk])

    assert capsys.readouterr().out == (
        "rrf 0.0300 | FAISS rank 1 | BM25 rank 2 | "
        "[iss.txt, chunk 0]\n"
    )


def test_print_rerank_results_includes_model_score_and_reason(capsys) -> None:
    results = [
        RerankResult(
            DocumentChunk("iss.txt", 0, "ISS research.", [1.0]),
            score=0.9,
            reason="The chunk directly answers the query.",
        )
    ]

    semantic_search.print_rerank_results(results)

    assert capsys.readouterr().out == (
        "rerank 0.9000 | [iss.txt, chunk 0] | "
        "The chunk directly answers the query.\n"
    )


def test_run_both_searches_returns_independent_rankings() -> None:
    class SearchRetriever:
        def search_faiss_bm25_rrf_and_rerank(
            self, query, top_k, rrf_top_k, source_file_filter, search_query
        ):
            assert (query, top_k) == ("ISS research", 2)
            assert rrf_top_k == semantic_search.RRF_TOP_K
            assert source_file_filter is None
            assert search_query is None
            return [DocumentChunk("iss.txt", 0, "semantic", [1.0])], [
                BM25SearchResult(
                    score=1.0, chunk=DocumentChunk("iss.txt", 1, "bm25", [1.0])
                )
            ], [
                DocumentChunk("iss.txt", 2, "rrf", [1.0], rrf_score=0.03)
            ], [
                RerankResult(
                    DocumentChunk("iss.txt", 3, "reranked", [1.0]),
                    score=1.0,
                    reason="Directly relevant.",
                )
            ], "ISS research rewritten"

    faiss_results, bm25_results, rrf_results, rerank_results, rewritten_query = (
        semantic_search.run_both_searches("ISS research", SearchRetriever(), top_k=2)
    )

    assert faiss_results[0].text == "semantic"
    assert bm25_results[0].chunk.text == "bm25"
    assert rrf_results[0].text == "rrf"
    assert rerank_results[0].chunk.text == "reranked"
    assert rewritten_query == "ISS research rewritten"


def test_default_search_prints_the_retrieval_plan_and_reranked_results(
    monkeypatch, capsys
) -> None:
    loaded_retriever = types.SimpleNamespace(
        validate_source_file_filter=lambda source_file: (
            None
            if source_file == "iss.txt"
            else (_ for _ in ()).throw(AssertionError("Unexpected source file"))
        )
    )
    monkeypatch.setattr(
        semantic_search, "load_retriever", lambda *_args: loaded_retriever
    )
    monkeypatch.setattr(
        semantic_search,
        "RetrievalPlanner",
        lambda: types.SimpleNamespace(
            infer=lambda query: RetrievalPlan("ISS electrical power", "iss.txt")
        ),
    )
    def run_both_searches(_query, _retriever, **kwargs):
        assert kwargs == {
            "top_k": semantic_search.TOP_K,
            "source_file_filter": "iss.txt",
            "search_query": "ISS electrical power",
        }
        return [], [], [], [], "ISS electrical power"

    monkeypatch.setattr(semantic_search, "run_both_searches", run_both_searches)
    monkeypatch.setattr(
        sys,
        "argv",
        ["semantic_search.py", "What powers the ISS?"],
    )

    semantic_search.main()

    output = capsys.readouterr().out
    assert "Original query:\nWhat powers the ISS?" in output
    assert (
        "Retrieval plan:\n"
        "RetrievalPlan(search_query='ISS electrical power', "
        "source_file_filter='iss.txt')"
    ) in output
    assert "Rewritten query:\nISS electrical power" in output
    assert "Source file filter:\niss.txt" in output
    assert output.index("Original query:") < output.index("Rewritten query:")
    assert output.index("Rewritten query:") < output.index("FAISS results:")
    assert output.index("FAISS results:") < output.index("BM25 results:")
    assert output.index("BM25 results:") < output.index("RRF results:")
    assert output.index("RRF results:") < output.index("Reranked results:")
    assert output.index("Reranked results:") < output.index("Model costs (search;")


@pytest.mark.parametrize("mode", [None, "--faiss-search", "--bm25-search"])
@pytest.mark.parametrize("generate_answer", [False, True])
def test_search_modes_use_their_results_for_optional_answers(
    monkeypatch, capsys, mode, generate_answer
) -> None:
    question = "What powers the ISS?"
    source_file = "iss.txt"
    faiss_chunk = DocumentChunk(
        source_file, 0, "semantic", [1.0], similarity=0.8, rrf_score=0.03
    )
    bm25_chunk = DocumentChunk(source_file, 1, "keyword", [1.0])
    reranked_chunk = DocumentChunk(source_file, 2, "reranked", [1.0])
    expected_chunks = {
        None: [reranked_chunk],
        "--faiss-search": [faiss_chunk],
        "--bm25-search": [bm25_chunk],
    }
    loaded_retriever = types.SimpleNamespace(
        validate_source_file_filter=lambda source: None
    )

    def load_retriever(chunk_size, overlap_size):
        assert (chunk_size, overlap_size) == (200, 50)
        return loaded_retriever

    monkeypatch.setattr(semantic_search, "load_retriever", load_retriever)

    def infer(query):
        assert mode is None, "Single-method search must skip retrieval planning."
        assert query == question
        return RetrievalPlan("ISS electrical power", "hubble.txt")

    monkeypatch.setattr(
        semantic_search,
        "RetrievalPlanner",
        lambda: types.SimpleNamespace(infer=infer),
    )
    calls = []

    def check_search(query, search_retriever, kwargs, selected_mode):
        assert query == question
        assert search_retriever is loaded_retriever
        assert kwargs["top_k"] == 3
        assert kwargs["source_file_filter"] == source_file
        calls.append(selected_mode)

    def hybrid(query, search_retriever, **kwargs):
        check_search(query, search_retriever, kwargs, None)
        assert kwargs["search_query"] == "ISS electrical power"
        return (
            [faiss_chunk],
            [BM25SearchResult(1.0, bm25_chunk)],
            [faiss_chunk],
            [RerankResult(reranked_chunk, 0.9, "Relevant")],
            "ISS electrical power",
        )

    def faiss(query, search_retriever, **kwargs):
        check_search(query, search_retriever, kwargs, "--faiss-search")
        return [faiss_chunk]

    def bm25(query, search_retriever, **kwargs):
        check_search(query, search_retriever, kwargs, "--bm25-search")
        return [BM25SearchResult(1.0, bm25_chunk)]

    answer_calls = []

    def answer(query, chunks):
        assert query == question
        assert chunks == expected_chunks[mode]
        answer_calls.append(query)
        return "Solar panels."

    monkeypatch.setattr(semantic_search, "run_both_searches", hybrid)
    monkeypatch.setattr(semantic_search, "run_embedded_search", faiss)
    monkeypatch.setattr(semantic_search, "run_bm25_search", bm25)
    monkeypatch.setattr(semantic_search, "generate_rag_answer", answer)
    arguments = [
        "nasa-rag", question, "--top-k", "3", "--source-file", source_file,
        "--chunk-size", "200", "--overlap-size", "50",
    ]
    if mode:
        arguments.append(mode)
    if generate_answer:
        arguments.append("--generate-answer")
    monkeypatch.setattr(sys, "argv", arguments)

    semantic_search.main()

    assert calls == [mode]
    assert answer_calls == ([question] if generate_answer else [])
    output = capsys.readouterr().out
    assert ("Answer: Solar panels." in output) == generate_answer
    assert ("Reranked results:" in output) == (mode is None)


@pytest.mark.parametrize(
    "flags",
    [
        ["--faiss-search", "--bm25-search"],
        ["--both-searches"],
    ],
)
def test_invalid_search_modes_exit_before_loading_documents(
    monkeypatch, capsys, flags
) -> None:
    def unexpected_load(*_args):
        raise AssertionError("Invalid arguments must not load or embed documents.")

    monkeypatch.setattr(semantic_search, "load_retriever", unexpected_load)
    monkeypatch.setattr(sys, "argv", ["nasa-rag", "ISS power", *flags])

    with pytest.raises(SystemExit) as error:
        semantic_search.main()

    assert error.value.code == 2
    assert "error:" in capsys.readouterr().err


def test_embed_texts_returns_a_float32_matrix(monkeypatch) -> None:
    response = types.SimpleNamespace(
        data=[
            types.SimpleNamespace(index=1, embedding=[3.0, 4.0]),
            types.SimpleNamespace(index=0, embedding=[1.0, 2.0]),
        ]
    )
    client = type(
        "Client",
        (),
        {
            "__init__": lambda self: setattr(
                self,
                "embeddings",
                types.SimpleNamespace(create=lambda **kwargs: response),
            )
        },
    )
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=client))

    embeddings = embedder.embed_texts(["first", "second"], source="nasa.txt")

    assert embeddings.dtype == np.float32
    assert embeddings.shape == (2, 2)
    assert embeddings.tolist() == [[1.0, 2.0], [3.0, 4.0]]


def test_embed_query_raises_embedding_error_for_api_failure(monkeypatch) -> None:
    def fail_request(**kwargs):
        raise RuntimeError("API unavailable")

    client = type(
        "Client",
        (),
        {
            "__init__": lambda self: setattr(
                self,
                "embeddings",
                types.SimpleNamespace(create=fail_request),
            )
        },
    )
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=client))

    try:
        embedder.embed_query("When was NASA founded?")
    except embedder.EmbeddingError as error:
        assert isinstance(error.__cause__, RuntimeError)
        assert str(error) == "Unable to embed the query."
    else:
        raise AssertionError("Expected EmbeddingError for an API failure.")


def test_embed_texts_raises_embedding_error_for_api_failure(monkeypatch) -> None:
    def fail_request(**kwargs):
        raise RuntimeError("API unavailable")

    client = type(
        "Client",
        (),
        {
            "__init__": lambda self: setattr(
                self,
                "embeddings",
                types.SimpleNamespace(create=fail_request),
            )
        },
    )
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=client))

    try:
        embedder.embed_texts(["NASA document"], source="nasa.txt")
    except embedder.EmbeddingError as error:
        assert isinstance(error.__cause__, RuntimeError)
        assert str(error) == "Unable to embed text chunks."
    else:
        raise AssertionError("Expected EmbeddingError for an API failure.")


def test_generate_answer_uses_context_and_question(monkeypatch, caplog) -> None:
    caplog.set_level(logging.INFO, logger=generator.__name__)
    response = types.SimpleNamespace(output_text="NASA was founded in 1958.")
    request = {}

    def create_response(**kwargs):
        request.update(kwargs)
        return response

    client = type(
        "Client",
        (),
        {
            "__init__": lambda self: setattr(
                self,
                "responses",
                types.SimpleNamespace(create=create_response),
            )
        },
    )
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=client))

    answer = generator.generate_answer(
        "NASA was established in 1958.", "When was NASA founded?"
    )

    assert answer == "NASA was founded in 1958."
    assert "Context:\nNASA was established in 1958." in caplog.text
    assert "Question:\nWhen was NASA founded?" in caplog.text
    assert request["instructions"] == generator.GENERATION_INSTRUCTIONS


def test_generate_answer_wraps_api_failures(monkeypatch) -> None:
    def fail_request(**kwargs):
        raise RuntimeError("Generation API unavailable")

    client = type(
        "Client",
        (),
        {
            "__init__": lambda self: setattr(
                self,
                "responses",
                types.SimpleNamespace(create=fail_request),
            )
        },
    )
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=client))

    try:
        generator.generate_answer("NASA context", "What is NASA?")
    except generator.GenerationError as error:
        assert isinstance(error.__cause__, RuntimeError)
        assert str(error) == "Unable to generate an answer."
    else:
        raise AssertionError("Expected GenerationError for an API failure.")


def test_generate_answer_rejects_empty_model_output(monkeypatch) -> None:
    response = types.SimpleNamespace(output_text="   ")
    client = type(
        "Client",
        (),
        {
            "__init__": lambda self: setattr(
                self,
                "responses",
                types.SimpleNamespace(create=lambda **kwargs: response),
            )
        },
    )
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=client))

    try:
        generator.generate_answer("NASA context", "What is NASA?")
    except generator.GenerationError as error:
        assert error.__cause__ is None
        assert str(error) == "The generation API returned an empty answer."
    else:
        raise AssertionError("Expected GenerationError for empty model output.")


def test_build_context_formats_retrieved_chunks() -> None:
    results = [
        DocumentChunk("hubble.txt", 0, "Hubble has five instruments.", [1.0]),
        DocumentChunk("iss.txt", 2, "The ISS supports research.", [1.0]),
    ]

    context = generator.build_context(results)

    assert context == (
        "[hubble.txt, chunk 0]\nHubble has five instruments.\n\n"
        "---\n\n[iss.txt, chunk 2]\nThe ISS supports research."
    )

    assert generator.build_chunk_references(results) == [
        "[hubble.txt, chunk 0]",
        "[iss.txt, chunk 2]",
    ]


def test_validate_answer_citations_appends_warning_for_invalid_citation() -> None:
    answer = generator.validate_answer_citations(
        "Hubble has five instruments. [hubble.txt, chunk 99]",
        ["[hubble.txt, chunk 0]"],
    )

    assert answer.endswith(
        "[Validation warning: citations not in retrieved chunks: "
        "[hubble.txt, chunk 99]]"
    )


def test_validate_answer_citations_keeps_valid_citation() -> None:
    answer = "Hubble has five instruments. [hubble.txt, chunk 0]"

    assert (
        generator.validate_answer_citations(answer, ["[hubble.txt, chunk 0]"])
        == answer
    )


def test_validate_answer_citations_keeps_answer_without_citations() -> None:
    answer = "Hubble has five instruments."

    assert (
        generator.validate_answer_citations(answer, ["[hubble.txt, chunk 0]"])
        == answer
    )


def test_generate_rag_answer_builds_context_before_generating(monkeypatch) -> None:
    results = [DocumentChunk("hubble.txt", 0, "Hubble has five instruments.", [1.0])]
    request = {}

    def generate_without_citation(context, question):
        request["context"] = context
        request["question"] = question
        return "Answer without citation."

    monkeypatch.setattr(
        semantic_search, "generate_answer", generate_without_citation
    )

    answer = semantic_search.generate_rag_answer("How many instruments?", results)

    assert request == {
        "context": "[hubble.txt, chunk 0]\nHubble has five instruments.",
        "question": "How many instruments?",
    }
    assert answer == "Answer without citation."


def test_create_index_adds_every_embedding_vector() -> None:
    matrix = np.array([[3.0, 4.0], [0.0, 2.0]], dtype=np.float32)

    index = vector_store.create_index(matrix)

    assert index.d == 2
    assert index.ntotal == 2
    indexed_vectors = index.reconstruct_n(0, 2)
    assert np.allclose(np.linalg.norm(indexed_vectors, axis=1), [1.0, 1.0])
    scores, indexes = index.search(
        np.array([[0.6, 0.8]], dtype=np.float32), k=1
    )
    assert scores.tolist() == [[1.0]]
    assert indexes.tolist() == [[0]]


def test_create_index_rejects_invalid_embedding_matrices() -> None:
    invalid_matrices = [
        np.array([1.0, 2.0], dtype=np.float32),
        np.array([[0.0, 0.0]], dtype=np.float32),
        np.array([[np.nan, 1.0]], dtype=np.float32),
    ]

    for matrix in invalid_matrices:
        try:
            vector_store.create_index(matrix)
        except ValueError:
            continue
        raise AssertionError("Expected invalid embedding matrix to be rejected.")


def test_create_index_wraps_faiss_failures(monkeypatch) -> None:
    def fail_index_creation(_dimension):
        raise RuntimeError("FAISS unavailable")

    monkeypatch.setattr(vector_store.faiss, "IndexFlatIP", fail_index_creation)

    try:
        vector_store.create_index(np.array([[1.0, 0.0]], dtype=np.float32))
    except vector_store.VectorStoreError as error:
        assert isinstance(error.__cause__, RuntimeError)
        assert str(error) == "Unable to create FAISS index."
    else:
        raise AssertionError("Expected VectorStoreError for a FAISS failure.")


def test_validate_index_rejects_mismatched_chunk_metadata() -> None:
    index = vector_store.create_index(
        np.array([[1.0, 0.0], [0.0, 1.0], [1.0, 1.0]], dtype=np.float32)
    )
    chunks = [
        DocumentChunk("a.txt", 0, "first", [1.0, 0.0]),
        DocumentChunk("b.txt", 0, "second", [0.0, 1.0]),
    ]

    try:
        vector_store.validate_index(index, chunks)
    except vector_store.VectorStoreError as error:
        assert str(error) == "Index contains 3 vectors but metadata contains 2 chunks."
    else:
        raise AssertionError("Expected mismatched index metadata to be rejected.")


def test_create_query_matrix_normalizes_the_query_embedding() -> None:
    query_matrix = vector_store.create_query_matrix([3.0, 4.0])

    assert query_matrix.dtype == np.float32
    assert query_matrix.shape == (1, 2)
    assert np.allclose(query_matrix, [[0.6, 0.8]])
    assert np.allclose(np.linalg.norm(query_matrix, axis=1), [1.0])


def test_create_query_matrix_rejects_zero_and_nonfinite_vectors() -> None:
    for embedding in ([0.0, 0.0], [np.inf, 1.0]):
        try:
            vector_store.create_query_matrix(embedding)
        except ValueError:
            continue
        raise AssertionError("Expected invalid query embedding to be rejected.")


def test_faiss_retriever_returns_the_top_k_document_chunks(tmp_path) -> None:
    chunks = [
        DocumentChunk("a.txt", 0, "first", [1.0, 0.0]),
        DocumentChunk("b.txt", 0, "second", [0.0, 1.0]),
    ]
    faiss_search = faiss_retriever.FaissRetriever(tmp_path / "document.index")
    faiss_search.load(chunks)

    ranked_chunks = faiss_search.search([1.0, 0.0], top_k=1)

    assert ranked_chunks == [chunks[0]]
    assert ranked_chunks[0].similarity == 1.0


def test_faiss_retriever_rejects_query_dimension_mismatch(tmp_path) -> None:
    faiss_search = faiss_retriever.FaissRetriever(tmp_path / "document.index")
    faiss_search.load([DocumentChunk("a.txt", 0, "first", [1.0, 0.0])])

    try:
        faiss_search.search([1.0, 0.0, 0.0], top_k=1)
    except ValueError as error:
        assert str(error) == "Query embedding dimension does not match the FAISS index."
    else:
        raise AssertionError("Expected query/index dimension mismatch to be rejected.")


def test_faiss_retriever_wraps_faiss_search_failures(monkeypatch, tmp_path) -> None:
    class BrokenIndex:
        d = 2
        ntotal = 1

        def search(self, query_matrix, top_k):
            raise RuntimeError("FAISS search failed")

    generic_retriever = retriever.Retriever(tmp_path)
    generic_retriever.faiss_retriever.document_chunks = [
        DocumentChunk("a.txt", 0, "first", [1.0, 0.0])
    ]
    generic_retriever.faiss_retriever.index = BrokenIndex()
    monkeypatch.setattr(retriever, "embed_query", lambda _query: [1.0, 0.0])
    monkeypatch.setattr(generic_retriever.query_rewriter, "rewrite", lambda query: query)

    try:
        generic_retriever.search("find first", top_k=1)
    except retriever.RetrievalError as error:
        assert isinstance(error.__cause__, RuntimeError)
        assert str(error) == "Unable to search the FAISS index."
    else:
        raise AssertionError("Expected RetrievalError for a FAISS search failure.")


def test_faiss_retriever_wraps_load_failures(monkeypatch, tmp_path) -> None:
    def fail_load(*_args, **_kwargs):
        raise OSError("Cache unavailable")

    monkeypatch.setattr(retriever, "load_and_embed_directory", fail_load)

    try:
        retriever.Retriever(tmp_path).load()
    except retriever.RetrievalError as error:
        assert isinstance(error.__cause__, OSError)
        assert str(error) == "Unable to load the retriever."
    else:
        raise AssertionError("Expected RetrievalError for a load failure.")


def test_load_or_create_index_reuses_a_compatible_cache(monkeypatch, tmp_path) -> None:
    matrix = np.array([[3.0, 4.0], [0.0, 2.0]], dtype=np.float32)
    cache_path = tmp_path / "document.index"

    created_index = vector_store.load_or_create_index(matrix, cache_path)

    def fail_if_called(_matrix):
        raise AssertionError("A compatible FAISS cache should be reused.")

    monkeypatch.setattr(vector_store, "create_index", fail_if_called)
    cached_index = vector_store.load_or_create_index(matrix, cache_path)

    assert cache_path.is_file()
    assert created_index.ntotal == cached_index.ntotal == 2
    assert created_index.d == cached_index.d == 2
