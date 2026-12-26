"""Vector DB RAG engine backed by ChromaDB (with zero-dependency Vercel fallback), Hinglish normalization, and PDF/DOCX/MD/TXT ingestion."""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import time
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    import chromadb
    from chromadb.api.types import Documents, EmbeddingFunction, Embeddings
except ImportError:
    chromadb = None  # type: ignore[assignment]
    Documents = list[str]  # type: ignore[misc,assignment]
    Embeddings = list[list[float]]  # type: ignore[misc,assignment]

    class EmbeddingFunction:  # type: ignore[no-redef]
        def __class_getitem__(cls, _item: Any) -> type:
            return cls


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


_TOKEN_RE = re.compile(r"[a-z0-9\u0900-\u097fáéíóúüñàâçéèêëîïôùûäöß]+")
_STOPWORDS = {
    "the", "is", "are", "a", "an", "of", "to", "for", "in", "on", "at", "by", "and",
    "or", "be", "can", "do", "does", "what", "how", "when", "where", "who", "i", "my",
    "we", "our", "you", "your", "it", "this", "that", "with", "from", "about", "many",
    "much", "if", "as", "per", "any", "all", "bhai", "meri", "mera", "mere", "hai", "hain",
    "kya", "kab", "kaise", "aur", "mein", "ko", "ka", "ki", "ke",
    "de", "la", "el", "los", "las", "un", "una", "en", "por", "para", "con", "que", "como", "cuantos", "cuántos",
    "le", "les", "des", "du", "et", "est", "sont", "pour", "avec", "dans", "sur", "combien", "quel", "quelle",
    "der", "die", "das", "und", "ist", "sind", "für", "mit", "auf", "wie", "viele", "was", "mein", "meine",
}
_HINGLISH_SYNONYMS = {
    # Hinglish & Hindi
    "chhutti": "leave",
    "chhuttiyan": "leave",
    "chutti": "leave",
    "chuttiyan": "leave",
    "tyohar": "holidays",
    "holiday": "holidays",
    "chhuti": "leave",
    "tankhwah": "payroll",
    "kharcha": "reimbursement",
    "paisa": "stipend",
    "net": "wifi",
    "छुट्टी": "leave",
    "छुट्टियां": "leave",
    "छुट्टियाँ": "leave",
    "सार्वजनिक": "public",
    "अवकाश": "holidays",
    "त्योहार": "holidays",
    "साल": "year",
    "लैपटॉप": "laptop",
    "वाईफाई": "wifi",
    "पॉलिसी": "policy",
    "नीति": "policy",
    "प्रतिपूर्ति": "reimbursement",
    "वीपीएन": "vpn",
    # Spanish
    "vacaciones": "leave",
    "permiso": "leave",
    "permisos": "leave",
    "festivo": "holidays",
    "festivos": "holidays",
    "feriado": "holidays",
    "feriados": "holidays",
    "públicos": "public",
    "publicos": "public",
    "público": "public",
    "días": "days",
    "dias": "days",
    "año": "year",
    "reembolso": "reimbursement",
    "portatil": "laptop",
    "portátil": "laptop",
    "teletrabajo": "wfh",
    "politica": "policy",
    "política": "policy",
    # French
    "conges": "leave",
    "congés": "leave",
    "feries": "holidays",
    "fériés": "holidays",
    "jours": "days",
    "an": "year",
    "remboursement": "reimbursement",
    "ordinateur": "laptop",
    "teletravail": "wfh",
    "télétravail": "wfh",
    "politique": "policy",
    # German
    "urlaub": "leave",
    "urlaubstage": "leave",
    "feiertage": "holidays",
    "feiertag": "holidays",
    "gesetzliche": "public",
    "jahr": "year",
    "erstattung": "reimbursement",
    "richtlinie": "policy",
    "homeoffice": "wfh",
}


def _normalize_tokens(text: str) -> list[str]:
    raw = _TOKEN_RE.findall(text.lower())
    out = []
    for t in raw:
        t = _HINGLISH_SYNONYMS.get(t, t)
        if t not in _STOPWORDS and len(t) > 1:
            out.append(t)
    return out or raw or ["empty"]


def _gemini_embed_text(text: str, api_key: str) -> list[float] | None:
    """Optional real Gemini embedding (text-embedding-004) with fast timeout & zero-crash fallback."""
    if not api_key or os.getenv("LLM_PROVIDER", "").lower() == "local":
        return None
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/text-embedding-004:embedContent?key={api_key}"
        payload = json.dumps({
            "model": "models/text-embedding-004",
            "content": {"parts": [{"text": text[:2000]}]},
        }).encode("utf-8")
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=4.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        vals = (data.get("embedding") or {}).get("values")
        if isinstance(vals, list) and len(vals) >= 64:
            norm = math.sqrt(sum(float(v) * float(v) for v in vals)) or 1.0
            return [float(v) / norm for v in vals]
    except Exception:
        return None
    return None


class DeterministicHashEmbedding(EmbeddingFunction[Documents]):
    """Lightweight deterministic 384-dim embedder (zero heavy weights, <5ms query)."""

    def __init__(self, dim: int = 384) -> None:
        self.dim = dim

    @staticmethod
    def name() -> str:
        return "deterministic_hash_384"

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for tok in _normalize_tokens(text):
            for feat, w in ((f"w:{tok}", 2.0), (f"p:{tok[:5]}", 1.2)):
                h = int(hashlib.blake2b(feat.encode("utf-8"), digest_size=8).hexdigest(), 16)
                idx = h % self.dim
                sign = 1.0 if ((h >> 16) & 1) == 0 else -1.0
                vec[idx] += sign * w
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def __call__(self, input: Documents) -> Embeddings:  # noqa: A002
        return [self._embed_one(doc) for doc in input]


class _InMemoryCosineCollection:
    """Zero-dependency cosine vector collection matching ChromaDB's query/upsert/delete API."""

    def __init__(self, embedder: DeterministicHashEmbedding) -> None:
        self._embedder = embedder
        self._items: dict[str, tuple[str, dict[str, Any], list[float]]] = {}

    def count(self) -> int:
        return len(self._items)

    def upsert(self, ids: list[str], documents: list[str], metadatas: list[dict[str, Any]]) -> None:
        vecs = self._embedder(documents)
        for cid, doc, meta, vec in zip(ids, documents, metadatas, vecs):
            self._items[cid] = (doc, meta, vec)

    def delete(self, ids: list[str]) -> None:
        for cid in ids:
            self._items.pop(cid, None)

    def query(self, query_texts: list[str], n_results: int = 3) -> dict[str, Any]:
        q_vec = self._embedder(query_texts)[0]
        scored = []
        for cid, (doc, meta, vec) in self._items.items():
            cos = sum(a * b for a, b in zip(q_vec, vec))
            scored.append((1.0 - cos, cid, doc, meta))
        scored.sort(key=lambda x: x[0])
        top = scored[:n_results]
        return {
            "ids": [[x[1] for x in top]],
            "documents": [[x[2] for x in top]],
            "metadatas": [[x[3] for x in top]],
            "distances": [[x[0] for x in top]],
        }


def parse_uploaded_file(filename: str, raw_bytes: bytes) -> str:
    """Extract clean markdown/plain text from uploaded PDF, DOCX, MD, or TXT files."""
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(raw_bytes))
        pages = []
        for i, page in enumerate(reader.pages, start=1):
            txt = (page.extract_text() or "").strip()
            if txt:
                pages.append(f"## Page {i}\n{txt}")
        return "\n\n".join(pages).strip()

    if ext == ".docx":
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            xml_bytes = zf.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        paras = []
        for p in root.findall(".//w:p", ns):
            texts = [t.text for t in p.findall(".//w:t", ns) if t.text]
            line = "".join(texts).strip()
            if not line:
                continue
            pstyle = p.find(".//w:pStyle", ns)
            style_val = (pstyle.attrib.get(f"{{{ns['w']}}}val", "") if pstyle is not None else "").lower()
            if "heading1" in style_val:
                paras.append(f"# {line}")
            elif "heading" in style_val:
                paras.append(f"## {line}")
            else:
                paras.append(line)
        return "\n\n".join(paras).strip()

    return raw_bytes.decode("utf-8", errors="replace").strip()


class PolicyVectorStore:
    """ChromaDB-backed vector store (with serverless fallback) for HR & IT policy handbooks."""

    COLLECTION_NAME = "hr_it_policies"

    def __init__(self, docs_dir: str | Path, persist_dir: str | Path | None = None, ephemeral: bool = False) -> None:
        self.docs_dir = Path(docs_dir)
        self.embedder = DeterministicHashEmbedding(dim=384)
        if chromadb is None:
            self.client = None
            self.collection = _InMemoryCosineCollection(self.embedder)
        else:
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
        self._doc_chunk_ids: dict[str, list[str]] = {}
        self.raw_docs: dict[str, dict[str, Any]] = {}
        self._semantic_vectors: dict[str, list[float]] = {}
        self._query_cache: dict[str, tuple[float, list[PolicyChunk]]] = {}
        self.cache_hits = 0
        self.cache_lookups = 0
        self.last_cache_hit = False
        self.embedding_mode = "hybrid-gemini-pgvector" if (os.getenv("GEMINI_API_KEY") and os.getenv("LLM_PROVIDER", "").lower() != "local") else "hybrid-deterministic-384"
        self.index_documents()

    def _split_markdown_text(self, filename: str, text: str) -> tuple[str, list[dict[str, str]]]:
        lines = text.splitlines()
        doc_title = Path(filename).stem.replace("_", " ").title()
        current_section = "Overview"
        buf: list[str] = []
        sections: list[dict[str, str]] = []

        def flush() -> None:
            body = "\n".join(buf).strip()
            if body:
                sections.append(
                    {
                        "source": filename,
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

        # Paragraph chunk fallback for plain text / PDFs without markdown headings
        if not sections and text.strip():
            paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
            for i, para in enumerate(paragraphs[:20], start=1):
                sections.append(
                    {
                        "source": filename,
                        "title": doc_title,
                        "section": f"Section {i}",
                        "content": f"{doc_title} — Section {i}\n{para}",
                    }
                )
        return doc_title, sections

    def index_documents(self) -> int:
        if not self.docs_dir.exists():
            return 0
        ids: list[str] = []
        docs: list[str] = []
        metas: list[dict[str, Any]] = []
        for md_file in sorted(self.docs_dir.glob("*.md")):
            raw_text = md_file.read_text(encoding="utf-8")
            doc_title, sections = self._split_markdown_text(md_file.name, raw_text)
            self.raw_docs[md_file.name] = {
                "filename": md_file.name,
                "title": doc_title,
                "sections": [s["section"] for s in sections],
                "content": raw_text,
                "chars": len(raw_text),
                "custom": False,
            }
            cids = []
            for idx, sec in enumerate(sections):
                cid = f"{md_file.stem}__{idx}"
                cids.append(cid)
                ids.append(cid)
                docs.append(sec["content"])
                metas.append({"source": sec["source"], "section": sec["section"], "title": sec["title"]})
                self._chunk_tokens[cid] = {t for t in _normalize_tokens(sec["content"]) if len(t) > 2}
            self._doc_chunk_ids[md_file.name] = cids
        if ids:
            self.collection.upsert(ids=ids, documents=docs, metadatas=metas)
        return len(ids)

    def add_document(self, title: str, content: str, filename: str | None = None, custom: bool = True) -> dict[str, Any]:
        """Dynamically index a new company policy document at runtime for immediate RAG retrieval."""
        clean_title = title.strip() or "Custom Policy"
        slug = re.sub(r"[^a-z0-9]+", "_", clean_title.lower()).strip("_") or "custom_policy"
        fname = filename or f"{slug}.md"
        if not fname.endswith(".md"):
            fname = Path(fname).stem + ".md"
        full_md = content.strip()
        if not full_md.startswith("# "):
            full_md = f"# {clean_title}\n\n{full_md}"

        doc_title, sections = self._split_markdown_text(fname, full_md)
        if not sections:
            sections = [{"source": fname, "title": doc_title, "section": "Policy Guidelines", "content": f"{doc_title}\n{full_md}"}]

        # Remove old chunks if overwriting
        if fname in self._doc_chunk_ids:
            self.remove_document(fname)

        ids, docs, metas = [], [], []
        stem = Path(fname).stem
        for idx, sec in enumerate(sections):
            cid = f"{stem}__{idx}"
            ids.append(cid)
            docs.append(sec["content"])
            metas.append({"source": fname, "section": sec["section"], "title": doc_title})
            self._chunk_tokens[cid] = {t for t in _normalize_tokens(sec["content"]) if len(t) > 2}
        self.collection.upsert(ids=ids, documents=docs, metadatas=metas)
        self._doc_chunk_ids[fname] = ids
        self._query_cache.clear()
        # Persist vector chunks durably into Postgres/SQLite (with real Gemini embeddings when configured)
        try:
            from mcp_server.server import save_kb_vector_chunks

            api_key = os.getenv("GEMINI_API_KEY", "").strip()
            vec_rows = []
            for cid, sec_txt, meta in zip(ids, docs, metas):
                gvec = _gemini_embed_text(sec_txt, api_key) if custom else None
                vec = gvec or self.embedder._embed_one(sec_txt)
                if gvec:
                    self._semantic_vectors[cid] = gvec
                vec_rows.append((cid, fname, meta["section"], sec_txt, vec, "text-embedding-004" if gvec else "deterministic-384"))
            save_kb_vector_chunks(vec_rows)
        except Exception:
            pass
        record = {
            "filename": fname,
            "title": doc_title,
            "sections": [s["section"] for s in sections],
            "content": full_md,
            "chars": len(full_md),
            "custom": custom,
        }
        self.raw_docs[fname] = record
        return record

    def remove_document(self, filename: str) -> bool:
        if filename not in self.raw_docs:
            return False
        if not self.raw_docs[filename].get("custom"):
            return False
        cids = self._doc_chunk_ids.pop(filename, [])
        if cids:
            try:
                self.collection.delete(ids=cids)
            except Exception:
                pass
            for cid in cids:
                self._chunk_tokens.pop(cid, None)
                self._semantic_vectors.pop(cid, None)
        self.raw_docs.pop(filename, None)
        self._query_cache.clear()
        try:
            from mcp_server.server import delete_kb_vector_chunks
            delete_kb_vector_chunks(filename)
        except Exception:
            pass
        return True

    def list_documents(self) -> list[dict[str, Any]]:
        return list(self.raw_docs.values())

    def search(self, query: str, top_k: int = 4, min_score: float = 0.27) -> list[PolicyChunk]:
        self.cache_lookups += 1
        self.last_cache_hit = False
        if self.collection.count() == 0:
            return []
        cache_key = f"{query.strip().lower()}|{top_k}|{min_score:.2f}"
        cached = self._query_cache.get(cache_key)
        if cached and (time.time() - cached[0]) < 180.0:
            self.cache_hits += 1
            self.last_cache_hit = True
            return list(cached[1])

        res = self.collection.query(query_texts=[query], n_results=min(top_k, self.collection.count()))
        ids = res.get("ids", [[]])[0]
        docs = res.get("documents", [[]])[0]
        metas = res.get("metadatas", [[]])[0]
        dists = res.get("distances", [[]])[0]

        q_tokens = {t for t in _normalize_tokens(query) if len(t) > 2}
        generic_meta = {"company", "policy", "policies", "rule", "rules", "office", "employee", "employees", "work"}
        specific_q = q_tokens - generic_meta

        # Optional Gemini dense vector boost when custom semantic vectors exist
        q_gvec = None
        if self._semantic_vectors:
            q_gvec = _gemini_embed_text(query, os.getenv("GEMINI_API_KEY", "").strip())

        chunks: list[PolicyChunk] = []
        for cid, doc, meta, dist in zip(ids, docs, metas, dists):
            cosine_sim = max(0.0, 1.0 - float(dist))
            if q_gvec and cid in self._semantic_vectors and len(self._semantic_vectors[cid]) == len(q_gvec):
                g_sim = max(0.0, sum(a * b for a, b in zip(q_gvec, self._semantic_vectors[cid])))
                cosine_sim = max(cosine_sim, g_sim)
            c_tokens = self._chunk_tokens.get(cid, set())
            # Prevent false-positive matches when a query has specific nouns/verbs that never appear in the chunk
            if len(specific_q) >= 2 and not (specific_q & c_tokens) and not (q_gvec and cid in self._semantic_vectors and cosine_sim >= 0.62):
                continue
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
        self._query_cache[cache_key] = (time.time(), list(chunks))
        return chunks
