import json
import os
import subprocess
import sys


class ModelStages:
    def __init__(self, config: dict):
        self.config = config

    def _run(self, payload: dict):
        timeout = self.config["embedding"].get("worker_timeout_seconds", 300)
        try:
            env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
            process = subprocess.run([sys.executable, "-m", "semantic_guard_rag.model_worker"],
                                     input=json.dumps(payload), text=True, encoding="utf-8",
                                     errors="replace", capture_output=True, timeout=timeout,
                                     check=True, env=env)
            return json.loads(process.stdout)
        except (subprocess.SubprocessError, ValueError) as exc:
            detail = getattr(exc, "stderr", "") or str(exc)
            raise RuntimeError(f"Model stage failed: {detail[-1500:]}") from exc

    @property
    def embedding_identity(self) -> str:
        config = self.config["embedding"]
        return (f"{config['model']}|normalized|seq={config['max_sequence_length']}"
                "|review-chunks=v1")

    def embed(self, text: str) -> list[float]:
        config = self.config["embedding"]
        vectors = self._run({"operation": "embed", "model": config["model"],
                             "device": config["device"], "max_length": config["max_sequence_length"],
                             "texts": [text]})
        if len(vectors) != 1 or len(vectors[0]) != 768:
            raise RuntimeError("Embedding worker returned an invalid vector")
        return vectors[0]

    def rerank(self, question: str, texts: list[str]) -> list[float]:
        config = self.config["reranking"]
        scores = self._run({"operation": "rerank", "model": config["model"],
                            "device": config["device"], "max_length": config["max_length"],
                            "pairs": [[question, text] for text in texts]})
        if len(scores) != len(texts):
            raise RuntimeError("Reranker returned an invalid number of scores")
        return scores


def vector_literal(vector: list[float]) -> str:
    import math

    if len(vector) != 768 or not all(math.isfinite(value) for value in vector):
        raise ValueError("Expected 768 finite vector values")
    return "[" + ",".join(str(float(value)) for value in vector) + "]"
