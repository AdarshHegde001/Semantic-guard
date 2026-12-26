import unittest
from unittest.mock import MagicMock, patch

from semantic_guard_rag.config import load_config
from semantic_guard_rag.engine import RagEngine
from semantic_guard_rag.evaluation import RetrievalTrace
from semantic_guard_rag.schemas import Answer, QueryPlan


class TraceTests(unittest.TestCase):
    def test_trace_keeps_scored_candidates_served_products_and_llm_evidence(self):
        config = load_config()
        config["telemetry"]["enabled"] = False
        config["evaluation"]["candidate_limit"] = 50
        products = [
            {"product_id": str(i), "title": "Headphones", "contextual_text": "Headphones " + str(i),
             "description": "Wireless", "specifications": {}, "features": []}
            for i in range(3)
        ]
        catalog = MagicMock()
        catalog.resolve.return_value = []
        catalog.has_embeddings.return_value = True
        catalog.lexical.return_value = [{**products[0], "lexical_score": 0.4}]
        catalog.dense.return_value = [{**p, "distance": 0.1 + i / 10} for i, p in enumerate(products)]
        engine = RagEngine("unused", config)
        engine.models = MagicMock()
        engine.models.embedding_identity = "test"
        engine.models.embed.return_value = [1.0] + [0.0] * 767
        engine.models.rerank.side_effect = lambda question, texts: [float(i) for i in range(len(texts))]
        engine.llm = MagicMock()
        engine.llm.extract.return_value = QueryPlan(intent="semantic_recommendation", semantic_query="headphones")
        engine.llm.generate.side_effect = lambda question, evidence: Answer(
            answer="A recommendation", citations=[evidence["products"][0]["evidence_id"]])
        trace = RetrievalTrace()
        try:
            with patch("semantic_guard_rag.engine.psycopg.connect"), \
                 patch("semantic_guard_rag.engine.Catalog", return_value=catalog):
                result = engine.run("headphones", limit=1, trace=trace)
            self.assertEqual(len(trace.query_embedding), 768)
            self.assertEqual(len(trace.candidates), 3)
            self.assertEqual(trace.final_ids, [result.products[0]["product_id"]])
            self.assertEqual(trace.llm_ids, trace.final_ids)
            self.assertAlmostEqual(trace.candidates[0]["dense_similarity"], 0.9)
            engine.models.embed.assert_called_once_with("headphones")
            self.assertEqual(result.answer, "A recommendation")
        finally:
            engine.close()
