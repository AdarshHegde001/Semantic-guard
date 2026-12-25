from decimal import Decimal

import pytest

from semantic_guard_ingestion import normalize
from semantic_guard_ingestion.embeddings import split_review, vector_literal


@pytest.mark.parametrize(("raw", "expected"), [
    ("$1,299.95", Decimal("1299.95")), ("19.99", Decimal("19.99")),
    (None, None), ("19-25", None), ("1,2", None), ("free", None), ("-1", None),
])
def test_price(raw, expected):
    assert normalize.price_value(raw) == expected


def test_product_preserves_source_and_category():
    row = {"product_id": "b012", "title": "Monitor", "categories": [],
           "source_record_json": '{"categories":["Electronics","Monitors"]}',
           "details_json": '{"Weight":"2 pounds"}', "features": ["HDMI"],
           "average_rating": 4.5, "rating_count": 10}
    result = normalize.product(row, "Electronics")
    assert result["product_id"] == "B012"
    assert result["category_path"] == ["Electronics", "Monitors"]
    assert result["specifications"]["Weight"] == "2 pounds"
    assert result["price"] is None and result["currency"] is None
    assert "HDMI" in result["contextual_text"]


def test_review_and_vectors():
    r = normalize.review({"parent_asin": "b012", "review_id": "r1", "rating": 9,
                          "text": "Good\x00 screen", "timestamp": 0})
    assert r["product_id"] == "B012" and r["rating"] is None
    assert r["review_text"] == "Good screen"
    assert r["created_at"].year == 1970
    assert len(split_review(None, "x" * 2500)) > 1
    assert split_review(None, "") == []
    with pytest.raises(ValueError):
        vector_literal([0.0])


def test_numeric_attributes_are_conservative():
    values = normalize.numeric_specs({"Item Weight": "2 kg", "Storage": "1 TB",
                                      "Dimensions": "2 x 3 inches", "Range": "2-4 W"})
    assert {a["name"]: (a["value"], a["unit"]) for a in values} == {
        "item_weight": (2000, "g"), "storage": (1000, "GB")
    }


def test_model_identifiers():
    result = normalize.product({"product_id": "b001", "details_json":
                                '{"Item model number":"MX-20","Color":"Black"}'}, "Electronics")
    assert result["identifiers"] == ["B001", "MX-20"]
