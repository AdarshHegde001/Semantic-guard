import re
import time
import uuid

import psycopg

from .catalog import Catalog, ClarificationRequired
from .fusion import reciprocal_rank_fusion
from .models import ModelStages
from .ollama import Ollama, OllamaError
from .response import ShoppingResponseGenerator
from .schemas import QueryPlan, QueryResult
from .telemetry import TelemetryWriter


def public_product(product: dict) -> dict:
    return {key: value for key, value in product.items()
            if key not in ("contextual_text", "lexical_score", "distance")}


class RagEngine:
    """Local request pipeline. Call close when finished to drain telemetry."""

    def __init__(self, dsn: str, config: dict):
        self.dsn = dsn
        self.config = config
        self.llm = Ollama(config["ollama"])
        self.response_generator = ShoppingResponseGenerator(
            self.llm,
            config["retrieval"]["context_chars"],
            config["retrieval"].get("max_evidence_chars", 9000),
            config["ollama"].get("answer_tokens", 512),
        )
        self.models = ModelStages(config)
        telemetry = config["telemetry"]
        self.telemetry = TelemetryWriter(dsn, telemetry["enabled"], telemetry["queue_size"])

    def close(self):
        self.telemetry.close()

    def run(self, question: str, limit: int | None = None, session_id: str | None = None,
            generate: bool = True, *, request_id: str | None = None,
            context: dict | None = None, trace=None) -> QueryResult:
        question = question.strip()
        if not question or len(question) > 4000:
            raise ValueError("Question must contain 1 to 4000 characters")
        settings = self.config["retrieval"]
        limit = settings["default_limit"] if limit is None else limit
        if not 1 <= limit <= settings["max_limit"]:
            raise ValueError(f"Limit must be between 1 and {settings['max_limit']}")
        request_id = request_id or str(uuid.uuid4())
        start = time.perf_counter()
        metadata = {"timings_ms": {}, "embedding_model": self.models.embedding_identity}
        if context is not None:
            metadata["evaluation"] = context
        event = {"request_id": request_id, "session_id": session_id, "question": question,
                 "metadata": metadata}
        if trace is not None:
            trace.embedding_model = self.models.embedding_identity
            trace.query_embedding = self.models.embed(question)
            event["vector"] = trace.query_embedding
        try:
            plan = self.llm.extract(question)
        except OllamaError:
            match = re.fullmatch(r"(?:find |lookup |look up )?(?:asin )?([Bb]0[A-Za-z0-9]{8})[?.]?", question)
            if match:
                plan = QueryPlan(intent="product_lookup", product_identifiers=[match.group(1).upper()])
            else:
                metadata["error"] = "query_understanding_failed"
                self.telemetry.submit(event)
                raise
        event.update(intent=plan.intent, filters=plan.filters.model_dump(mode="json"))
        metadata["timings_ms"]["query_understanding"] = (time.perf_counter() - start) * 1000
        result = QueryResult(request_id=request_id, plan=plan, metadata=metadata)
        metadata = result.metadata
        event["metadata"] = metadata
        try:
            if plan.intent == "out_of_scope":
                result.answer = "I can help with questions about the product catalogue."
                return result
            if plan.clarification:
                result.answer = plan.clarification
                return result
            if plan.intent == "product_comparison" and len(set(
                plan.comparison_products + plan.product_identifiers
            )) < 2:
                raise ClarificationRequired("Provide two or more product names or ASINs to compare.")
            with psycopg.connect(self.dsn, connect_timeout=5) as conn:
                conn.execute("SET TRANSACTION READ ONLY")
                catalog = Catalog(conn, self.config.get("attribute_aliases", {}))
                ids = catalog.resolve(plan)
                if plan.intent == "product_comparison" and len(ids) < 2:
                    raise ClarificationRequired("The comparison needs two distinct products.")
                event["filters"] = plan.filters.model_dump(mode="json")
                if plan.filters.price and not plan.filters.price.currency:
                    result.warnings.append("Price filters use stored numeric prices without a known currency.")
                if plan.sort.startswith("price") and not (plan.filters.price and plan.filters.price.currency):
                    result.warnings.append("Price ordering may compare values with unknown or different currencies.")
                if plan.intent == "count_products":
                    if plan.semantic_query.strip():
                        raise ClarificationRequired("A catalogue count requires explicit structured filters. Specify a category or identifiers.")
                    count = catalog.count(plan, ids)
                    metadata["count"] = count
                    result.answer = f"{count} products match the structured filters."
                    return result
                search_start = time.perf_counter()
                query = plan.semantic_query.strip()
                if not query and not ids and plan.intent in ("semantic_recommendation", "general_product_question"):
                    query = question
                vector = None
                if query and not ids:
                    if not catalog.has_embeddings(self.models.embedding_identity):
                        raise RuntimeError("No compatible product embeddings found. Check the ingestion model configuration.")
                    vector = (trace.query_embedding if trace is not None and query == question
                              else self.models.embed(query))
                    if trace is None:
                        event["vector"] = vector
                    lexical = catalog.lexical(query, plan, ids, settings["lexical_candidates"])
                    dense = catalog.dense(vector, self.models.embedding_identity, plan, ids,
                                          settings["dense_candidates"], settings.get("exact_fallback", True))
                    ranked = reciprocal_rank_fusion(lexical, dense, settings["rrf_k"])
                    metadata["retrieval_mode"] = "hybrid"
                else:
                    candidate_limit = self.config["evaluation"]["candidate_limit"] if trace is not None else 0
                    rows = catalog.list_products(plan, ids, max(limit, self.config["reranking"]["shortlist"], candidate_limit))
                    ranked = [{"product": row, "ranks": {}} for row in rows]
                    metadata["retrieval_mode"] = "structured"
                metadata["timings_ms"]["retrieval"] = (time.perf_counter() - search_start) * 1000
                event["candidates"] = [item["product"]["product_id"] for item in ranked]
                metadata["ranks"] = [{"product_id": item["product"]["product_id"],
                                      **{k: v for k, v in item.items() if k != "product"}}
                                     for item in ranked]
                rerank = self.config["reranking"]
                evaluation_scores = {}
                if trace is not None and ranked:
                    stage_start = time.perf_counter()
                    pool = ranked[:self.config["evaluation"]["candidate_limit"]]
                    scores = self.models.rerank(question, [item["product"]["contextual_text"] for item in pool])
                    if len(scores) != len(pool):
                        raise RuntimeError("Evaluation reranker returned an invalid number of scores")
                    for item, score in zip(pool, scores):
                        pid = item["product"]["product_id"]
                        evaluation_scores[pid] = score
                        distance = item.get("distance")
                        trace.candidates.append({
                            "product_id": pid,
                            "dense_similarity": 1.0 - distance if distance is not None else None,
                            "lexical_score": item.get("lexical_score"),
                            "rrf_score": item.get("rrf_score"),
                            "rerank_score": score,
                        })
                    metadata["timings_ms"]["evaluation_scoring"] = (time.perf_counter() - stage_start) * 1000
                if query and not ids and rerank["enabled"] and ranked:
                    shortlist = ranked[:rerank["shortlist"]]
                    stage_start = time.perf_counter()
                    if trace is not None:
                        scores = [evaluation_scores[item["product"]["product_id"]] for item in shortlist]
                    else:
                        scores = self.models.rerank(question, [item["product"]["contextual_text"] for item in shortlist])
                    for item, score in zip(shortlist, scores):
                        item["rerank_score"] = score
                    ranked = sorted(shortlist, key=lambda item: (-item["rerank_score"], item["product"]["product_id"]))
                    metadata["rerank_scores"] = {item["product"]["product_id"]: item["rerank_score"] for item in ranked}
                    metadata["timings_ms"]["reranking"] = (time.perf_counter() - stage_start) * 1000
                if plan.sort != "relevance" and query and not ids:
                    field, reverse = {"price_asc": ("price", False), "price_desc": ("price", True),
                                      "rating_desc": ("average_rating", True), "rating_asc": ("average_rating", False),
                                      "rating_count_desc": ("rating_count", True)}[plan.sort]
                    known = [r for r in ranked if r["product"][field] is not None]
                    unknown = [r for r in ranked if r["product"][field] is None]
                    ranked = sorted(known, key=lambda r: r["product"][field], reverse=reverse) + unknown
                    result.warnings.append("Requested sorting applies to retrieved candidates.")
                selected = [item["product"] for item in ranked[:limit]]
                result.products = [public_product(row) for row in selected]
                if trace is not None:
                    trace.final_ids = [row["product_id"] for row in selected]
                event["products"] = [row["product_id"] for row in selected]
                if selected and (plan.needs_reviews or plan.intent == "review_search"):
                    review_start = time.perf_counter()
                    review_vector = self.models.embed(plan.review_query or question)
                    if "vector" not in event:
                        event["vector"] = review_vector
                    result.reviews = catalog.reviews(event["products"], review_vector, self.models.embedding_identity,
                                                     settings["review_limit"], settings["review_candidates"],
                                                     plan.review_perspective)
                    if not result.reviews:
                        result.warnings.append("No compatible review evidence was found for the selected products.")
                    event["reviews"] = [f"{r['product_id']}:{r['review_id']}" for r in result.reviews]
                    metadata["timings_ms"]["reviews"] = (time.perf_counter() - review_start) * 1000
            if generate:
                if not result.products:
                    result.answer = "No products matched the requested constraints."
                else:
                    generation_start = time.perf_counter()
                    answer, citations, warning = self.response_generator.generate(
                        question,
                        result.products,
                        result.reviews,
                        question + " " + " ".join(plan.requested_attributes),
                        trace=trace,
                    )
                    if warning:
                        result.answer = "The retrieved evidence was insufficient to produce a cited answer."
                        result.warnings.append(warning)
                    else:
                        result.answer, result.citations = answer, citations
                    metadata["timings_ms"]["generation"] = (time.perf_counter() - generation_start) * 1000
            return result
        except ClarificationRequired as exc:
            result.answer = str(exc)
            result.warnings.append(str(exc))
            return result
        finally:
            metadata["timings_ms"]["total"] = (time.perf_counter() - start) * 1000
            self.telemetry.submit(event)
