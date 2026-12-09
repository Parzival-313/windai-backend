"""Schemas for `/api/v1/docs/search` RAG retrieval endpoint."""

from pydantic import BaseModel, Field


class DocSearchHitOut(BaseModel):
    source: str = Field(description="Markdown source filename inside rag_docs/.")
    content: str = Field(description="Retrieved markdown chunk text.")
    score: float = Field(description="Cosine similarity score in [-1, 1] (higher is closer).")


class DocSearchOut(BaseModel):
    query: str
    count: int
    results: list[DocSearchHitOut]
