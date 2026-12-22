"""Vector DB RAG engine backed by ChromaDB with section-level policy citations."""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import chromadb
from chromadb.api.types import Documents, EmbeddingFunction, Embeddings


@dataclass
class PolicyChunk:
    chunk_id: str
    source: str
    section: str
    content: str
    score: float

    @property
    def citation(self) -> str:
        return f"[{self.source} § {self.section}]"


_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = {
    "the", "is", "are", "a", "an", "of", "to", "for", "in", "on", "at", "by", "and",
    "or", "be", "can", "do", "does", "what", "how", "when", "where", "who", "i", "my",
    "we", "our", "you", "your", "it", "this", "that", "with", "from", "about", "many",
    "much", "if", "as", "per", "any", "all",
}


class DeterministicHashEmbedding(EmbeddingFunction[Documents]):
    """Lightweight deterministic BoW + character-trigram hashing embedder (384-dim).

    Works completely offline with zero 500MB model downloads so ChromaDB indexes and
    queries in milliseconds inside Docker, pytest, and local dev.
    """

    def __init__(self, dim: int = 384) -> None:
        self.dim = dim

    @staticmethod
    def name() -> str:
        return "deterministic_hash_384"

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        tokens = [t for t in _TOKEN_RE.findall(text.lower()) if t not in _STOPWORDS and len(t) > 1]
        if not tokens:
            tokens = _TOKEN_RE.findall(text.lower()) or ["empty"]
        for tok in tokens:
            # Word feature (weight 2.0) + stem prefix feature (weight 1.2)
            for feat, w in ((f"w:{tok}", 2.0), (f"p:{tok[:5]}", 1.2)):
                h = int(hashlib.blake2b(feat.encode("utf-8"), digest_size=8).hexdigest(), 16)
                idx = h % self.dim
                sign = 1.0 if ((h >> 16) & 1) == 0 else -1.0
                vec[idx] += sign * w
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def __call__(self, input: Documents) -> Embeddings:  # noqa: A002
        return [self._embed_one(doc) for doc in input]


def _split_markdown_sections(md_path: Path) -> list[dict[str, str]]:
    text = md_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    doc_title = md_path.stem.replace("_", " ").title()
    current_section = "Overview"
    buf: list[str] = []
    sections: list[dict[str, str]] = []

    def flush() -> None:
        body = "\n".join(buf).strip()
        if body:
            sections.append(
                {
                    "source": md_path.name,
                    "title": doc_title,
                    "section": current_section,
                    "content": f"{doc_title} — {current_section}\n{body}",
                }
            )

    for line in lines:
        if line.startswith("# ") and not line.startswith("## "):
            doc_title = line[2:].strip()
        elif line.startswith("## "):
            flush()
            buf = []
            current_section = line[3:].strip()
        else:
            buf.append(line)
    flush()
    return sections


class PolicyVectorStore:
    """ChromaDB-backed vector store for HR & IT policy documents."""

    COLLECTION_NAME = "hr_it_policies"

    def __init__(self, docs_dir: str | Path, persist_dir: str | Path | None = None, ephemeral: bool = False) -> None:
        self.docs_dir = Path(docs_dir)
        self.embedder = DeterministicHashEmbedding(dim=384)
        if ephemeral or persist_dir is None:
            self.client = chromadb.EphemeralClient()
        else:
            Path(persist_dir).mkdir(parents=True, exist_ok=True)
            self.client = chromadb.PersistentClient(path=str(persist_dir))
        self.collection = self.client.get_or_create_collection(
            name=self.COLLECTION_NAME,
            embedding_function=self.embedder,
            metadata={"hnsw:space": "cosine"},
        )
        self._chunk_tokens: dict[str, set[str]] = {}
        self.index_documents()

    def index_documents(self) -> int:
        if not self.docs_dir.exists():
            return 0
        ids: list[str] = []
        docs: list[str] = []
        metas: list[dict[str, Any]] = []
        for md_file in sorted(self.docs_dir.glob("*.md")):
            for idx, sec in enumerate(_split_markdown_sections(md_file)):
                cid = f"{md_file.stem}__{idx}"
                ids.append(cid)
                docs.append(sec["content"])
                metas.append({"source": sec["source"], "section": sec["section"], "title": sec["title"]})
                self._chunk_tokens[cid] = {
                    t for t in _TOKEN_RE.findall(sec["content"].lower()) if t not in _STOPWORDS and len(t) > 2
                }
        if ids:
            self.collection.upsert(ids=ids, documents=docs, metadatas=metas)
        return len(ids)

    def search(self, query: str, top_k: int = 3, min_score: float = 0.22) -> list[PolicyChunk]:
        if self.collection.count() == 0:
            return []
        res = self.collection.query(query_texts=[query], n_results=min(top_k, self.collection.count()))
        ids = res.get("ids", [[]])[0]
        docs = res.get("documents", [[]])[0]
        metas = res.get("metadatas", [[]])[0]
        dists = res.get("distances", [[]])[0]

        q_tokens = {t for t in _TOKEN_RE.findall(query.lower()) if t not in _STOPWORDS and len(t) > 2}

        chunks: list[PolicyChunk] = []
        for cid, doc, meta, dist in zip(ids, docs, metas, dists):
            cosine_sim = max(0.0, 1.0 - float(dist))
            c_tokens = self._chunk_tokens.get(cid, set())
            overlap = len(q_tokens & c_tokens) / max(1, len(q_tokens)) if q_tokens else 0.0
            blended = round(0.65 * cosine_sim + 0.35 * overlap, 4)
            if blended >= min_score:
                chunks.append(
                    PolicyChunk(
                        chunk_id=cid,
                        source=str(meta.get("source", "policy.md")),
                        section=str(meta.get("section", "General")),
                        content=doc,
                        score=blended,
                    )
                )
        chunks.sort(key=lambda c: c.score, reverse=True)
        return chunks
