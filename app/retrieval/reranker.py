from sentence_transformers import CrossEncoder

from app.observability.logger import logger


RERANKER_MODEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"


print("Initializing reranker model...")


reranker_model = CrossEncoder(
    RERANKER_MODEL
)


def rerank_documents(
    query: str,
    documents: list,
    top_k: int = 4,
):

    logger.info(
        "reranking_started",
        candidate_documents=len(documents),
    )

    pairs = [
        (query, doc["content"])
        for doc in documents
    ]

    scores = reranker_model.predict(
        pairs
    )

    reranked_results = []

    for doc, score in zip(documents, scores):

        doc["rerank_score"] = float(score)

        reranked_results.append(doc)

    reranked_results.sort(
        key=lambda item: item["rerank_score"],
        reverse=True,
    )

    logger.info(
        "reranking_completed",
        returned_documents=min(
            top_k,
            len(reranked_results),
        ),
    )

    return reranked_results[:top_k]


def rerank_documents_multi_query(
    queries,
    documents: list,
    top_k: int = 4,
):
    """Score each document against every query phrasing and
    keep its best score.

    A single paraphrase (e.g. an LLM-rewritten query) can score
    a genuinely relevant document below any fixed threshold
    while the original wording scores it well; taking the max
    over phrasings removes that single-point-of-failure.
    """

    unique_queries = []
    for query in queries:
        if query and query not in unique_queries:
            unique_queries.append(query)
    if not unique_queries or not documents:
        return []

    best = {}
    for query in unique_queries:
        pairs = [(query, doc["content"]) for doc in documents]
        scores = reranker_model.predict(pairs)
        for doc, score in zip(documents, scores):
            key = doc["content"]
            if (
                key not in best
                or float(score) > best[key]["rerank_score"]
            ):
                best[key] = {
                    **doc,
                    "rerank_score": float(score),
                }

    ranked = sorted(
        best.values(),
        key=lambda item: item["rerank_score"],
        reverse=True,
    )
    return ranked[:top_k]