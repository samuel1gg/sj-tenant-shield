import chromadb
from chromadb.config import Settings as ChromaSettings
from typing import Optional
from config import get_settings
from utils import get_logger

logger = get_logger(__name__)
settings = get_settings()

_client: Optional[chromadb.AsyncHttpClient] = None
_collection = None


async def get_chroma_client():
    global _client
    if _client is None:
        _client = await chromadb.AsyncHttpClient(
            host=settings.chroma_host,
            port=settings.chroma_port,
        )
    return _client


async def get_collection():
    global _collection
    if _collection is None:
        client = await get_chroma_client()
        _collection = await client.get_or_create_collection(
            name=settings.chroma_collection,
            metadata={"hnsw:space": "cosine"}
        )
    return _collection


async def store_case_embedding(case_id: str, text: str, metadata: dict) -> None:
    collection = await get_collection()
    await collection.upsert(
        ids=[case_id],
        documents=[text],
        metadatas=[metadata]
    )
    logger.info("vector_store.case_embedded", case_id=case_id)


async def search_similar_cases(query: str, n_results: int = 5) -> list[dict]:
    collection = await get_collection()
    results = await collection.query(
        query_texts=[query],
        n_results=n_results,
        include=["documents", "metadatas", "distances"]
    )
    similar = []
    for i, doc in enumerate(results["documents"][0]):
        similar.append({
            "document": doc,
            "metadata": results["metadatas"][0][i],
            "similarity": 1 - results["distances"][0][i]
        })
    return similar


async def store_legal_doc(doc_id: str, text: str, metadata: dict) -> None:
    client = await get_chroma_client()
    legal_collection = await client.get_or_create_collection("legal_documents")
    await legal_collection.upsert(
        ids=[doc_id],
        documents=[text],
        metadatas=[metadata]
    )


async def search_legal_docs(query: str, n_results: int = 8) -> list[dict]:
    client = await get_chroma_client()
    legal_collection = await client.get_or_create_collection("legal_documents")
    results = await legal_collection.query(
        query_texts=[query],
        n_results=n_results,
        include=["documents", "metadatas", "distances"]
    )
    docs = []
    for i, doc in enumerate(results["documents"][0]):
        docs.append({
            "content": doc,
            "metadata": results["metadatas"][0][i],
            "relevance": 1 - results["distances"][0][i]
        })
    return docs
