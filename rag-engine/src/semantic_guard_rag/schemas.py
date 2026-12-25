from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Bounds(StrictModel):
    minimum: Decimal | None = Field(default=None, ge=0)
    maximum: Decimal | None = Field(default=None, ge=0)
    minimum_inclusive: bool = True
    maximum_inclusive: bool = True

    @model_validator(mode="after")
    def valid_bounds(self):
        if self.minimum is not None and self.maximum is not None:
            if self.minimum > self.maximum or (
                self.minimum == self.maximum and not (self.minimum_inclusive and self.maximum_inclusive)
            ):
                raise ValueError("Empty numeric range")
        return self


class PriceBounds(Bounds):
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")


class NumericFilter(StrictModel):
    name: str = Field(min_length=1, max_length=100)
    unit: str = Field(min_length=1, max_length=20)
    bounds: Bounds


class Filters(StrictModel):
    brand: str | None = Field(default=None, max_length=200)
    category: str | None = Field(default=None, max_length=200)
    price: PriceBounds | None = None
    rating: Bounds | None = None
    availability: str | None = Field(default=None, max_length=100)
    numeric_attributes: list[NumericFilter] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def rating_range(self):
        if self.rating and any(v is not None and v > 5 for v in (self.rating.minimum, self.rating.maximum)):
            raise ValueError("Rating must be between 0 and 5")
        return self


Intent = Literal["product_search", "filtered_product_search", "semantic_recommendation",
                 "product_lookup", "product_comparison", "review_search", "attribute_search",
                 "general_product_question", "count_products", "out_of_scope"]


class QueryPlan(StrictModel):
    intent: Intent
    filters: Filters = Field(default_factory=Filters)
    semantic_query: str = Field(default="", max_length=2000)
    requested_attributes: list[str] = Field(default_factory=list, max_length=12)
    product_identifiers: list[str] = Field(default_factory=list, max_length=10)
    comparison_products: list[str] = Field(default_factory=list, max_length=5)
    needs_reviews: bool = False
    review_query: str = Field(default="", max_length=1000)
    review_perspective: Literal["any", "positive", "critical", "balanced"] = "any"
    sort: Literal["relevance", "price_asc", "price_desc", "rating_desc", "rating_asc", "rating_count_desc"] = "relevance"
    clarification: str | None = None


class Answer(StrictModel):
    answer: str
    citations: list[str] = Field(default_factory=list)


class QueryResult(StrictModel):
    request_id: str
    plan: QueryPlan
    products: list[dict] = Field(default_factory=list)
    reviews: list[dict] = Field(default_factory=list)
    answer: str | None = None
    citations: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    metadata: dict = Field(default_factory=dict)
