from django.conf import settings
from langchain_openai import ChatOpenAI

TOKEN_LIMIT = 128000
TOKEN_BUFFER = 2000
MODEL_NAME = "gpt-4.1-mini"

# Voyage AI hosted reranker
RERANK_THRESHOLD = 0.5  # starting point, tune it with the debug score log
RERANK_MODEL = settings.VOYAGE_RERANK_MODEL
RERANK_FALLBACK_K = 5  # chunks to use if reranking is skipped

llm = ChatOpenAI(
    model=MODEL_NAME,
    temperature=0.2,
    max_tokens=TOKEN_BUFFER,
)
