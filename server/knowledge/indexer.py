from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import structlog

logger = structlog.get_logger()


@dataclass(frozen=True)
class DatasetBuildSpec:
    dataset_name: str
    source_roots: list[Path]
    description: str
    model_name: str = "sentence-transformers/all-MiniLM-L6-v2"
    max_chunk_chars: int = 1200
    overlap_chars: int = 200
    min_chunk_chars: int = 200


TEXT_FILE_SUFFIXES = {".md", ".txt"}


def _iter_text_files(roots: Iterable[Path]) -> Iterable[Path]:
    for root in roots:
        if not root.exists():
            continue
        if root.is_file():
            if root.suffix.lower() in TEXT_FILE_SUFFIXES:
                yield root
            continue

        for p in root.rglob("*"):
            if not p.is_file():
                continue
            if p.suffix.lower() not in TEXT_FILE_SUFFIXES:
                continue
            yield p


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return ""


def _chunk_text(text: str, *, max_chars: int, overlap: int, min_chars: int) -> list[str]:
    t = (text or "").strip()
    if not t:
        return []

    # Paragraph-ish chunking that works well for markdown.
    paras = [p.strip() for p in t.split("\n\n") if p.strip()]
    chunks: list[str] = []
    buf: list[str] = []
    buf_len = 0

    def flush():
        nonlocal buf, buf_len
        if not buf:
            return
        s = "\n\n".join(buf).strip()
        if len(s) >= min_chars:
            chunks.append(s)
        buf = []
        buf_len = 0

    for para in paras:
        # If one paragraph is huge, hard-split it.
        if len(para) > max_chars:
            flush()
            start = 0
            while start < len(para):
                end = min(len(para), start + max_chars)
                piece = para[start:end].strip()
                if len(piece) >= min_chars:
                    chunks.append(piece)
                start = max(0, end - overlap)
            continue

        if buf_len + len(para) + (2 if buf else 0) <= max_chars:
            buf.append(para)
            buf_len += len(para) + (2 if buf_len else 0)
            continue

        flush()

        # Start new buffer with overlap from previous chunk if possible.
        if chunks and overlap > 0:
            prev = chunks[-1]
            tail = prev[-overlap:].strip()
            if tail:
                buf = [tail]
                buf_len = len(tail)

        buf.append(para)
        buf_len += len(para) + (2 if buf_len else 0)

    flush()
    return chunks


def ensure_dataset_built(*, datasets_root: Path, spec: DatasetBuildSpec) -> Path:
    """Ensure a FAISS dataset exists on disk; builds if missing.

    Layout:
      <datasets_root>/<dataset_name>/
        metadata.json
        manifest.json
        index/<something>.faiss
    """
    dataset_dir = datasets_root / spec.dataset_name
    metadata_path = dataset_dir / "metadata.json"
    index_dir = dataset_dir / "index"

    # Consider dataset built if metadata exists and index dir contains an index.
    if metadata_path.exists() and index_dir.exists() and any(index_dir.glob("*.faiss")):
        return dataset_dir

    dataset_dir.mkdir(parents=True, exist_ok=True)
    index_dir.mkdir(parents=True, exist_ok=True)

    try:
        import json
        import numpy as np

        try:
            import faiss  # type: ignore
        except Exception as exc:
            raise RuntimeError(
                "faiss-cpu is required for Knowledge/RAG. Install: pip install faiss-cpu"
            ) from exc

        try:
            from sentence_transformers import SentenceTransformer  # type: ignore
        except Exception as exc:
            raise RuntimeError(
                "sentence-transformers is required for Knowledge/RAG. Install: pip install sentence-transformers"
            ) from exc

        # Build documents list (one per chunk)
        docs: list[dict] = []
        file_count = 0

        for p in sorted(set(_iter_text_files(spec.source_roots))):
            file_count += 1
            raw = _read_text(p)
            chunks = _chunk_text(
                raw,
                max_chars=spec.max_chunk_chars,
                overlap=spec.overlap_chars,
                min_chars=spec.min_chunk_chars,
            )
            if not chunks:
                continue

            rel = None
            for root in spec.source_roots:
                try:
                    rel = str(p.relative_to(root))
                    break
                except Exception:
                    continue
            display_path = rel or str(p)

            for i, c in enumerate(chunks):
                title = f"{display_path}#{i+1}"
                docs.append(
                    {
                        "title": title,
                        "path": display_path,
                        "snippet": c[:400],
                        "content": c,
                    }
                )

        if not docs:
            # Still write empty dataset skeleton.
            metadata_path.write_text(json.dumps({"model": spec.model_name, "documents": []}, indent=2))
            (dataset_dir / "manifest.json").write_text(
                json.dumps(
                    {
                        "description": spec.description,
                        "document_count": 0,
                        "source_roots": [str(p) for p in spec.source_roots],
                    },
                    indent=2,
                )
            )
            return dataset_dir

        logger.info(
            "knowledge_build_start",
            dataset=spec.dataset_name,
            files=file_count,
            chunks=len(docs),
            model=spec.model_name,
        )

        # Force CPU to avoid VRAM contention with LLM/STT
        model = SentenceTransformer(spec.model_name, device="cpu")

        # Determine dimension from the first document
        dummy_emb = model.encode([docs[0]["content"]], convert_to_numpy=True)
        dim = int(dummy_emb.shape[1])
        index = faiss.IndexFlatIP(dim)

        # Process in batches to avoid OOM and CPU starvation
        batch_size = 32
        total_docs = len(docs)

        for i in range(0, total_docs, batch_size):
            batch_content = [d["content"] for d in docs[i : i + batch_size]]

            embeddings = model.encode(batch_content, convert_to_numpy=True, batch_size=len(batch_content))
            vecs = np.asarray(embeddings, dtype="float32")

            if vecs.ndim != 2:
                raise RuntimeError("Unexpected embeddings shape")

            faiss.normalize_L2(vecs)
            index.add(vecs)

            # Yield CPU briefly to prevent starving the event loop/other threads
            time.sleep(0.02)

        index_path = index_dir / "index.faiss"
        faiss.write_index(index, str(index_path))

        metadata_path.write_text(json.dumps({"model": spec.model_name, "documents": docs}, indent=2))
        (dataset_dir / "manifest.json").write_text(
            json.dumps(
                {
                    "description": spec.description,
                    "document_count": len(docs),
                    "source_roots": [str(p) for p in spec.source_roots],
                    "embedding_dimension": dim,
                    "embedding_model": spec.model_name,
                },
                indent=2,
            )
        )

        logger.info(
            "knowledge_build_done",
            dataset=spec.dataset_name,
            chunks=len(docs),
            dim=dim,
            index=str(index_path),
        )
        return dataset_dir

    except Exception as e:
        logger.error("knowledge_build_failed", dataset=spec.dataset_name, error=str(e))
        raise


def ensure_dataset_metadata(*, datasets_root: Path, spec: DatasetBuildSpec) -> tuple[Path, int]:
    """Ensure a dataset metadata skeleton exists without requiring embeddings.

    This is intended for environments where FAISS / sentence-transformers aren't
    installed or where embedding downloads are disabled. The resulting dataset is
    still usable for keyword fallback search (documents live in metadata.json).

    Returns: (dataset_dir, document_count)
    """
    import json

    dataset_dir = datasets_root / spec.dataset_name
    metadata_path = dataset_dir / "metadata.json"
    index_dir = dataset_dir / "index"
    manifest_path = dataset_dir / "manifest.json"

    dataset_dir.mkdir(parents=True, exist_ok=True)
    index_dir.mkdir(parents=True, exist_ok=True)

    docs: list[dict] = []
    file_count = 0

    for p in sorted(set(_iter_text_files(spec.source_roots))):
        file_count += 1
        raw = _read_text(p)
        chunks = _chunk_text(
            raw,
            max_chars=spec.max_chunk_chars,
            overlap=spec.overlap_chars,
            min_chars=spec.min_chunk_chars,
        )
        if not chunks:
            continue

        rel = None
        for root in spec.source_roots:
            try:
                rel = str(p.relative_to(root))
                break
            except Exception:
                continue
        display_path = rel or str(p)

        for i, c in enumerate(chunks):
            title = f"{display_path}#{i+1}"
            docs.append(
                {
                    "title": title,
                    "path": display_path,
                    "snippet": c[:400],
                    "content": c,
                }
            )

    logger.info(
        "knowledge_metadata_write",
        dataset=spec.dataset_name,
        files=file_count,
        chunks=len(docs),
        model=spec.model_name,
    )

    metadata_path.write_text(json.dumps({"model": spec.model_name, "documents": docs}, indent=2))
    manifest_path.write_text(
        json.dumps(
            {
                "description": spec.description,
                "document_count": len(docs),
                "source_roots": [str(p) for p in spec.source_roots],
            },
            indent=2,
        )
    )

    return dataset_dir, len(docs)


def default_datasets_root() -> Path:
    # Allow explicit override
    env_path = os.environ.get("FELIX_KNOWLEDGE_DATASETS_PATH")
    if env_path:
        return Path(env_path)

    # Repo-local default: <felix>/data/knowledge/datasets
    felix_root = Path(__file__).resolve().parents[2]
    return felix_root / "data" / "knowledge" / "datasets"
