"""Run as a separate CLI invocation so model memory is released on process exit."""
import math

import psycopg


def prepare_model(config: dict) -> None:
    """Populate the Hugging Face cache, using the same model as embedding."""
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(config["model"], device="cpu")
    dimension = getattr(model, "get_embedding_dimension", None) or model.get_sentence_embedding_dimension
    if dimension() != config.get("dimensions", 768):
        raise ValueError("Downloaded model dimension does not match the database schema")
    print(f"Embedding model ready: {config['model']}", flush=True)


def split_review(title: str | None, text: str, size: int = 1200, overlap: int = 200) -> list[str]:
    combined = " | ".join(part for part in (title, text) if part)
    if len(combined) <= size:
        return [combined] if combined else []
    return [combined[start:start + size] for start in range(0, len(combined), size - overlap)
            if combined[start:start + size].strip()]


def vector_literal(values) -> str:
    values = [float(v) for v in values]
    if len(values) != 768 or not all(math.isfinite(v) for v in values):
        raise ValueError("Expected 768 finite embedding values")
    return "[" + ",".join(str(v) for v in values) + "]"


def embed(dsn: str, config: dict, kind: str, batch_size: int | None = None,
          limit: int | None = None) -> int:
    from sentence_transformers import SentenceTransformer
    import numpy as np
    import torch

    device = config.get("device", "cpu")
    if device == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("CUDA is unavailable to PyTorch. Check the NVIDIA driver and PyTorch installation, or use --device cpu.")
    if device == "mps" and not torch.backends.mps.is_available():
        raise RuntimeError("Apple MPS is unavailable to PyTorch. Use --device cpu.")
    if config.get("dimensions", 768) != 768:
        raise ValueError("This schema requires 768 dimensions. Add a migration to change dimensions.")
    size = batch_size if batch_size is not None else config.get("batch_size", 8)
    if size < 1:
        raise ValueError("Batch size must be positive")
    if limit is not None and limit < 1:
        raise ValueError("Limit must be positive")
    page_limit = config.get("write_page_size", 128)
    if page_limit < 1:
        raise ValueError("Write page size must be positive")
    if config.get("device", "cpu") == "cpu":
        torch.set_num_threads(max(1, config.get("cpu_threads", 4)))
    model_name = config["model"]
    model = SentenceTransformer(model_name, device=device)
    model.max_seq_length = min(model.max_seq_length, config.get("max_sequence_length", 512))
    dimension = getattr(model, "get_embedding_dimension", None) or model.get_sentence_embedding_dimension
    if dimension() != 768:
        raise ValueError("Selected model does not produce 768 dimensions")
    # Include preprocessing settings in the identity used for resumability.
    identity = f"{model_name}|normalized|seq={model.max_seq_length}|review-chunks=v1"
    count = 0
    with psycopg.connect(dsn) as conn:
        last = None
        while True:
            page_size = min(page_limit, limit - count) if limit is not None else page_limit
            if page_size <= 0:
                break
            if kind == "products":
                rows = conn.execute(
                    "SELECT product_id, contextual_text FROM sg.products "
                    "WHERE (embedding IS NULL OR embedding_model IS DISTINCT FROM %s) "
                    "AND (%s::text IS NULL OR product_id > %s) ORDER BY product_id LIMIT %s",
                    (identity, last, last, page_size)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT product_id, review_id, title, review_text FROM sg.reviews "
                    "WHERE (embedding IS NULL OR embedding_model IS DISTINCT FROM %s) "
                    "AND ( %s::text IS NULL OR (product_id,review_id) > (%s,%s) ) "
                    "ORDER BY product_id,review_id LIMIT %s",
                    (identity, last[0] if last else None, last[0] if last else None,
                     last[1] if last else None, page_size)
                ).fetchall()
            if not rows:
                break
            if kind == "products":
                vectors = model.encode([r[1] for r in rows], batch_size=size,
                                       normalize_embeddings=True, show_progress_bar=False)
                updates = [(vector_literal(vec), identity, pid, text)
                           for (pid, text), vec in zip(rows, vectors)]
                with conn.cursor() as cursor:
                    cursor.executemany(
                        "UPDATE sg.products SET embedding=%s::vector, embedding_model=%s "
                        "WHERE product_id=%s AND contextual_text=%s",
                        updates
                    )
                last = rows[-1][0]
            else:
                chunks, spans = [], []
                for pid, rid, title, text in rows:
                    parts = split_review(title, text)
                    spans.append((pid, rid, title, text, len(chunks), len(parts)))
                    chunks.extend(parts)
                vectors = model.encode(chunks, batch_size=size, normalize_embeddings=True,
                                       show_progress_bar=False) if chunks else []
                updates = []
                for pid, rid, title, text, start, length in spans:
                    if not length:
                        continue
                    vec = np.mean(vectors[start:start + length], axis=0)
                    norm = np.linalg.norm(vec)
                    if norm:
                        vec = vec / norm
                    updates.append((vector_literal(vec), identity, pid, rid, title, text))
                with conn.cursor() as cursor:
                    cursor.executemany(
                        "UPDATE sg.reviews SET embedding=%s::vector, embedding_model=%s "
                        "WHERE product_id=%s AND review_id=%s AND title IS NOT DISTINCT FROM %s "
                        "AND review_text=%s",
                        updates
                    )
                last = (rows[-1][0], rows[-1][1])
            conn.commit()
            count += len(rows)
            print(f"Processed {count:,} {kind}", flush=True)
    return count
