import logging

import voyageai

from chats.models import DocumentChunk

from .config import RERANK_FALLBACK_K, RERANK_MODEL, RERANK_THRESHOLD

logger = logging.getLogger(__name__)


# reads VOYAGE_API_KEY from the environment
# timeout so a slow API call can't hang the chat request
# max_retries is the total number of attempts (tenacity stop_after_attempt),
# so 2 = one retry, only on rate limit / 503 / timeout
client = voyageai.Client(max_retries=2, timeout=10)


def rerank_chunks(query: str, chunks: list[DocumentChunk]) -> list[DocumentChunk]:
    if not chunks:
        return []

    try:
        result = client.rerank(
            query,
            [chunk.content for chunk in chunks],
            model=RERANK_MODEL,
        )
    except Exception:
        # API down, timeout, bad key, etc. -> answer without reranking
        logger.exception("Voyage rerank failed, using vector order")
        return chunks[:RERANK_FALLBACK_K]

    # helpful while tuning RERANK_THRESHOLD; remove later if noisy
    logger.debug(
        "rerank scores: %s",
        [round(r.relevance_score, 3) for r in result.results],
    )

    # results come back sorted by relevance_score, highest first
    # r.index points back to the position in the original chunks list
    filtered_chunks = [
        chunks[r.index] for r in result.results if r.relevance_score >= RERANK_THRESHOLD
    ]
    if not filtered_chunks:
        # if no chunks meet the threshold, return the top chunk
        return [chunks[result.results[0].index]]
    return filtered_chunks
