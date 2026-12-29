import os
import re
import math
import hashlib
import time
import httpx
from abc import ABC, abstractmethod
from typing import List, Tuple, Optional
from packages.code_intel.gemini import GeminiFailure, RETRYABLE_STATUSES, model_id

EMBEDDING_MODEL_NAME = os.getenv("EMBEDDING_MODEL_NAME", "models/gemini-embedding-2")
EMBEDDING_DIMENSION = int(os.getenv("EMBEDDING_DIMENSION", "768"))
LOCAL_EMBEDDING_MODEL = "repolens/deterministic-token-hash-v1"
MAX_EMBEDDING_DIMENSION = 16_000


class EmbeddingProviderError(RuntimeError):
    """An embedding request failed or produced an unusable vector set."""


class EmbeddingUnavailable(EmbeddingProviderError):
    """The embedding service remained unavailable after request-level retries."""


def validate_vectors(vectors: List[List[float]], count: int, dimension: int) -> None:
    if not isinstance(vectors, list) or len(vectors) != count or any(
        not isinstance(vector, list) or len(vector) != dimension or any(
            type(value) not in (int, float) or not -3.4028234663852886e38 <= value <= 3.4028234663852886e38
            for value in vector
        )
        for vector in vectors
    ):
        raise EmbeddingProviderError("Embedding provider returned an invalid vector set")

def normalize_l2(vector: List[float]) -> List[float]:
    """L2-normalize a vector to unit length."""
    norm = math.sqrt(sum(x * x for x in vector))
    if norm < 1e-12:
        return vector
    return [x / norm for x in vector]

class BaseEmbeddingProvider(ABC):
    """
    Abstract Base Class for Code Embedding Providers.
    Encapsulates standardized document title/content and query task formatting.
    """

    def __init__(self, model_name: str = EMBEDDING_MODEL_NAME, dimension: int = EMBEDDING_DIMENSION):
        if not 1 <= dimension <= MAX_EMBEDDING_DIMENSION:
            raise ValueError(f"Embedding dimension must be between 1 and {MAX_EMBEDDING_DIMENSION}")
        self._model_name = model_name
        self._dimension = dimension

    @property
    @abstractmethod
    def provider_id(self) -> str:
        """Identify the embedding space's provider independently of its configured model."""

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def dimension(self) -> int:
        return self._dimension

    @staticmethod
    def format_document(title: str, text: str) -> str:
        """Format an indexed document into standard representation: title: ... | text: ..."""
        t = title.strip() if title else "code"
        return f"title: {t} | text: {text.strip()}"

    @staticmethod
    def format_query(query: str) -> str:
        """Format a retrieval query into standard representation: task: code retrieval | query: ..."""
        return f"task: code retrieval | query: {query.strip()}"

    def embed_query(self, query: str) -> List[float]:
        """Embed a natural language or code query with standardized task prefix."""
        formatted = self.format_query(query)
        return self._embed_checked([formatted])[0]

    def embed_document(self, title: str, content: str) -> List[float]:
        """Embed a single document chunk with structured title metadata."""
        formatted = self.format_document(title, content)
        return self._embed_checked([formatted])[0]

    def embed_documents(self, items: List[Tuple[str, str]]) -> List[List[float]]:
        """
        Embed a list of (title, content) tuples in batches.
        """
        if not items:
            return []
        formatted_list = [self.format_document(t, c) for t, c in items]
        return self._embed_checked(formatted_list)

    def _embed_checked(self, formatted_texts: List[str]) -> List[List[float]]:
        vectors = self._embed_formatted_batch(formatted_texts)
        validate_vectors(vectors, len(formatted_texts), self.dimension)
        return vectors

    @abstractmethod
    def _embed_formatted_batch(self, formatted_texts: List[str]) -> List[List[float]]:
        """Internal batch embedding of pre-formatted text strings."""
        pass


class GeminiEmbeddingProvider(BaseEmbeddingProvider):
    """
    Production Embedding Provider utilizing Google Gemini API (gemini-embedding-2).
    Supports Matryoshka output_dimensionality and batching with backoff.
    """

    BATCH_SIZE: int = 64
    MAX_RETRIES: int = 4
    provider_id = "gemini"

    def __init__(self, api_key: str, model_name: str = EMBEDDING_MODEL_NAME, dimension: int = EMBEDDING_DIMENSION):
        try:
            clean_model = model_id(model_name)
        except GeminiFailure:
            raise EmbeddingProviderError("Invalid Gemini embedding model configuration") from None
        super().__init__(f"models/{clean_model}", dimension)
        self.api_key = api_key
        # Clean model name for REST endpoint if prefixed with models/
        self.endpoint_url = f"https://generativelanguage.googleapis.com/v1beta/models/{clean_model}:batchEmbedContents"

    def _embed_formatted_batch(self, formatted_texts: List[str]) -> List[List[float]]:
        all_embeddings: List[List[float]] = []

        for i in range(0, len(formatted_texts), self.BATCH_SIZE):
            chunk = formatted_texts[i : i + self.BATCH_SIZE]
            clean_model_path = self.model_name if self.model_name.startswith("models/") else f"models/{self.model_name}"

            requests_payload = []
            for text in chunk:
                req = {
                    "model": clean_model_path,
                    "content": {"parts": [{"text": text[:8000]}]},
                }
                if self.dimension:
                    req["outputDimensionality"] = self.dimension
                requests_payload.append(req)

            payload = {"requests": requests_payload}

            # Execute with synchronous httpx and exponential backoff
            embeddings_for_batch = self._execute_request_with_retry(payload, len(chunk))
            all_embeddings.extend(embeddings_for_batch)

        return all_embeddings

    def _execute_request_with_retry(self, payload: dict, expected_count: int) -> List[List[float]]:
        for attempt in range(self.MAX_RETRIES):
            try:
                with httpx.Client(timeout=10.0) as client:
                    resp = client.post(self.endpoint_url, json=payload, headers={"x-goog-api-key": self.api_key})
            except httpx.RequestError as exc:
                resp = None
                reason = "timeout" if isinstance(exc, httpx.TimeoutException) else "network error"
            if resp is not None:
                if resp.status_code == 200:
                    try:
                        vectors = [item["values"] for item in resp.json()["embeddings"]]
                    except (ValueError, KeyError, TypeError):
                        raise EmbeddingProviderError("Gemini returned malformed embeddings") from None
                    validate_vectors(vectors, expected_count, self.dimension)
                    return [normalize_l2(vector) for vector in vectors]
                if resp.status_code not in RETRYABLE_STATUSES:
                    raise EmbeddingProviderError(f"Gemini embedding request failed (HTTP {resp.status_code})")
                reason = f"HTTP {resp.status_code}"
            if attempt + 1 < self.MAX_RETRIES:
                time.sleep(2 ** attempt)
        raise EmbeddingUnavailable(f"Gemini embedding request failed after retries ({reason})")


class DeterministicLocalEmbeddingProvider(BaseEmbeddingProvider):
    """
    Deterministic, zero-dependency local embedding provider for testing and offline CI.
    Generates normalized float vectors of configured dimension using SHA-256 + token frequency hashing.
    """
    provider_id = "deterministic"

    def __init__(self, model_name: str = LOCAL_EMBEDDING_MODEL, dimension: int = EMBEDDING_DIMENSION):
        if model_name != LOCAL_EMBEDDING_MODEL:
            raise ValueError("Deterministic embeddings require their own model identity")
        super().__init__(model_name, dimension)

    def _embed_formatted_batch(self, formatted_texts: List[str]) -> List[List[float]]:
        results: List[List[float]] = []
        dim = self.dimension

        for text in formatted_texts:
            vec = [0.0] * dim
            # Extract tokens
            tokens = re.findall(r"\w+", text.lower())
            if not tokens:
                tokens = ["empty"]

            for token in tokens:
                # Hash token into 3 distinct coordinate slots with pseudo-random weights
                t_bytes = token.encode("utf-8")
                h1 = int(hashlib.sha256(t_bytes).hexdigest(), 16)
                h2 = int(hashlib.md5(t_bytes).hexdigest(), 16)
                h3 = int(hashlib.sha1(t_bytes).hexdigest(), 16)

                idx1 = h1 % dim
                idx2 = h2 % dim
                idx3 = h3 % dim

                w1 = ((h1 >> 8) % 1000) / 500.0 - 1.0
                w2 = ((h2 >> 8) % 1000) / 500.0 - 1.0
                w3 = ((h3 >> 8) % 1000) / 500.0 - 1.0

                vec[idx1] += w1
                vec[idx2] += w2
                vec[idx3] += w3

            results.append(normalize_l2(vec))

        return results


def get_embedding_provider(
    model_name: Optional[str] = None,
    dimension: Optional[int] = None
) -> BaseEmbeddingProvider:
    """
    Factory to retrieve active embedding provider.
    Returns GeminiEmbeddingProvider if GEMINI_API_KEY is present, else DeterministicLocalEmbeddingProvider.
    """
    m_name = model_name or os.getenv("EMBEDDING_MODEL_NAME", EMBEDDING_MODEL_NAME)
    d_dim = int(os.getenv("EMBEDDING_DIMENSION", str(EMBEDDING_DIMENSION))) if dimension is None else dimension
    api_key = os.getenv("GEMINI_API_KEY", "").strip()

    if api_key:
        return GeminiEmbeddingProvider(api_key=api_key, model_name=m_name, dimension=d_dim)
    return DeterministicLocalEmbeddingProvider(dimension=d_dim)
