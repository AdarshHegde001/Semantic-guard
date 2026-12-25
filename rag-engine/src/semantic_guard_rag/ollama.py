import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .schemas import QueryPlan


class OllamaError(RuntimeError):
    pass


class Ollama:
    def __init__(self, config: dict):
        self.url = config["url"].rstrip("/")
        self.model = config["model"]
        self.timeout = config.get("timeout_seconds", 180)
        self.keep_alive = config.get("keep_alive", 0)
        self.context_tokens = config.get("context_tokens", 4096)
        self.answer_tokens = config.get("answer_tokens", 512)
        self.extract_tokens = config.get("extract_tokens", 1024)

    def structured(self, messages: list[dict], schema, max_tokens: int):
        payload = {
            "model": self.model, "messages": messages, "stream": False,
            "format": schema.model_json_schema(),
            "options": {"temperature": 0, "num_ctx": self.context_tokens, "num_predict": max_tokens},
            "keep_alive": self.keep_alive,
        }
        request = Request(self.url + "/api/chat", data=json.dumps(payload).encode(),
                          headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urlopen(request, timeout=self.timeout) as response:
                body = json.load(response)
            return schema.model_validate_json(body["message"]["content"])
        except (HTTPError, URLError, TimeoutError, KeyError, ValueError) as exc:
            raise OllamaError(f"Ollama request or structured response failed for {self.model}: {exc}") from exc

    def extract(self, question: str) -> QueryPlan:
        instruction = """Extract a shopping query into the supplied JSON schema.
Use only constraints explicitly stated by the shopper. Separate price, rating,
storage, RAM and other specifications. Preserve strict bounds for 'under' and
inclusive bounds for 'at least'. Use null for unknown currency. Do not invent
brands, categories, prices or product IDs. Put descriptive preferences in
semantic_query. Put requested facts in requested_attributes. Set needs_reviews
for questions about buyer opinions. Use product_identifiers for explicit IDs,
comparison_products only when the shopper explicitly asks to compare two or
more identified products, and review_query for the review topic. A request to
find or recommend products is never a comparison. Product types such as
'Bluetooth headphones' and 'in-ear headphones' are search terms, not product
names to resolve. For product searches, copy the shopper's requested product
description into semantic_query. Do not leave semantic_query empty when the
shopper describes what they want to find.
Set review_perspective to critical for complaints, positive for praise, balanced
when both perspectives are requested, or any for general review relevance.
Set clarification when essential information is ambiguous. Use count_products
for a catalogue count and out_of_scope for unrelated requests. Choose sort only
when the shopper requests an ordering. Examples:
- 'Find wireless headphones for commuting' is product_search with
  semantic_query='wireless headphones for commuting', empty comparison_products,
  and no requested_attributes.
- 'Compare the Sony WH-1000XM5 and Bose QuietComfort Ultra' is
  product_comparison with those two exact product names in comparison_products.
Return the schema's JSON object."""
        plan = self.structured([{"role": "system", "content": instruction},
                                {"role": "user", "content": question}], QueryPlan, self.extract_tokens)
        # Defend the catalogue resolver from internally inconsistent model output.
        # Comparison names are resolved as exact product titles/IDs, so allowing
        # a generic search phrase through here turns parser hallucinations into
        # misleading "supply its ASIN" errors.
        if plan.intent != "product_comparison" and plan.comparison_products:
            plan.comparison_products = []
        if plan.intent in ("product_search", "filtered_product_search", "semantic_recommendation") \
                and not plan.semantic_query.strip() and not plan.product_identifiers:
            plan.semantic_query = question
        return plan
