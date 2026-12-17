from app.retrieval.vector_store import vector_store
from app.retrieval.hybrid_search import bm25_retriever
from app.retrieval.reranker import (
    rerank_documents_multi_query,
)
from app.retrieval.query_rewriter import rewrite_query

from app.observability.logger import logger


# CrossEncoder scores are logits. Measured on this KB with
# best-of-phrasing scoring: genuinely relevant queries score
# as low as -3.3 on their (correct) top hit when the phrasing
# differs from the document's, while off-topic queries score
# -7.3 or below on their top hit. -4.0 sits between those
# populations with margin on both sides; 0.0 was too strict
# and caused false "no relevant documents" escalations.
MIN_RELEVANT_RERANK_SCORE = -4.0


def filter_relevant_documents(
    documents,
    min_score: float = MIN_RELEVANT_RERANK_SCORE,
):
    """Drop reranked hits the cross-encoder judges irrelevant."""

    return [
        doc
        for doc in documents
        if float(doc.get("rerank_score", float("-inf"))) >= min_score
    ]


def dense_retrieve(
    query: str,
    top_k: int = 4,
    categories=None,
):

    search_kwargs = {}
    if categories:
        if len(categories) == 1:
            search_kwargs["filter"] = {
                "category": categories[0]
            }
        else:
            search_kwargs["filter"] = {
                "category": {"$in": list(categories)}
            }

    results = vector_store.similarity_search_with_score(
        query,
        k=top_k,
        **search_kwargs,
    )

    formatted_results = []

    for document, score in results:

        formatted_results.append(
            {
                "content": document.page_content,
                "metadata": document.metadata,
                "score": float(score),
                "retrieval_type": "dense",
            }
        )

    return formatted_results


def reciprocal_rank_fusion(
    dense_results,
    sparse_results,
    k: int = 60,
):

    fused_scores = {}

    all_results = dense_results + sparse_results

    for rank, result in enumerate(all_results):

        key = result["content"]

        if key not in fused_scores:

            fused_scores[key] = {
                "result": result,
                "score": 0,
            }

        fused_scores[key]["score"] += 1 / (
            rank + k
        )

    reranked = sorted(
        fused_scores.values(),
        key=lambda item: item["score"],
        reverse=True,
    )

    return [
        item["result"]
        for item in reranked
    ]


def retrieve_documents(
    query: str,
    top_k: int = 4,
    categories=None,
):

    logger.info(
        "hybrid_retrieval_started",
        query=query,
        categories=categories,
    )

    # Query rewriting is a recall aid, not a replacement: a
    # paraphrase can drift away from the document's wording.
    # Fall back to the original query if rewriting fails, and
    # generate candidates from BOTH phrasings below.
    try:
        rewritten_query = rewrite_query(query)
    except Exception as error:
        logger.warning(
            "query_rewrite_failed",
            error=str(error),
        )
        rewritten_query = query
    rewritten_query = (rewritten_query or "").strip() or query

    logger.info(
        "query_rewritten",
        original_query=query,
        rewritten_query=rewritten_query,
    )

    query_variants = []
    for variant in (query, rewritten_query):
        if variant and variant not in query_variants:
            query_variants.append(variant)

    # Candidate generation per phrasing (dense + BM25, fused),
    # optionally restricted to KB categories for domain agents.
    candidates_by_content = {}
    for variant in query_variants:
        dense_results = dense_retrieve(
            query=variant,
            top_k=top_k,
            categories=categories,
        )
        sparse_results = bm25_retriever.retrieve(
            query=variant,
            top_k=top_k,
            categories=categories,
        )
        for doc in reciprocal_rank_fusion(
            dense_results,
            sparse_results,
        ):
            candidates_by_content.setdefault(
                doc["content"], doc
            )

    candidates = list(candidates_by_content.values())

    logger.info(
        "hybrid_retrieval_completed",
        query_variants=len(query_variants),
        candidate_documents=len(candidates),
    )

    # Score candidates against every phrasing, keep the best.
    reranked_results = rerank_documents_multi_query(
        queries=query_variants,
        documents=candidates,
        top_k=top_k,
    )

    # Relevance gate: never hand the agents forced-fitting
    # context for questions the KB does not actually cover.
    relevant_results = filter_relevant_documents(
        reranked_results
    )

    logger.info(
        "reranked_results_ready",
        final_results=len(reranked_results),
        relevant_results=len(relevant_results),
    )

    return relevant_results