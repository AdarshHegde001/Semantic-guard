"""One process per model stage so memory is released when the stage ends."""
import contextlib
import json
import sys


def run(payload: dict):
    import torch

    device = payload["device"]
    if device == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("CUDA is unavailable to PyTorch")
    if device == "cpu":
        torch.set_num_threads(4)
    if payload["operation"] == "embed":
        from sentence_transformers import SentenceTransformer

        model = SentenceTransformer(payload["model"], device=device)
        model.max_seq_length = min(model.max_seq_length, payload["max_length"])
        if (getattr(model, "get_embedding_dimension", None) or model.get_sentence_embedding_dimension)() != 768:
            raise ValueError("Expected a 768 dimensional embedding model")
        return model.encode(payload["texts"], normalize_embeddings=True,
                            batch_size=8, show_progress_bar=False).tolist()
    if payload["operation"] == "rerank":
        from sentence_transformers import CrossEncoder

        model = CrossEncoder(payload["model"], device=device, max_length=payload["max_length"])
        scores = model.predict(payload["pairs"], batch_size=8, show_progress_bar=False)
        return [float(score) for score in scores.reshape(-1)]
    raise ValueError("Unknown model operation")


if __name__ == "__main__":
    payload = json.load(sys.stdin)
    with contextlib.redirect_stdout(sys.stderr):
        result = run(payload)
    json.dump(result, sys.stdout, allow_nan=False)
