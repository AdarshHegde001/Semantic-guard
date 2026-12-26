"""Build a reproducible, aggregate-only anchor snapshot from pilot Parquet files."""
import argparse
import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

from .common import atomic_json, digest

PILOT = ("Electronics", "Home_and_Kitchen", "Beauty_and_Personal_Care",
         "Cell_Phones_and_Accessories")


def price_edges(prices):
    if not prices:
        return []
    cents = sorted(round(v * 100) for v in prices)
    return sorted(set([cents[0], *(cents[(len(cents)-1)*i//4] for i in (1, 2, 3)), cents[-1] + 1]))


def build_snapshot(root: Path, categories=PILOT, per_category=12, minimum=25):
    import pyarrow.parquet as pq

    anchors = []
    sources = []
    for category in categories:
        path = root / category / "products.parquet"
        with path.open("rb") as stream:
            checksum = hashlib.file_digest(stream, "sha256").hexdigest()
        groups = defaultdict(lambda: {"count": 0, "brands": Counter(), "prices": [],
                                      "children": Counter(), "brand_prices": defaultdict(list)})
        skipped = 0
        parquet = pq.ParquetFile(path)
        for batch in parquet.iter_batches(batch_size=512, columns=["source_record_json", "brand", "price"]):
            for row in batch.to_pylist():
                try:
                    raw = json.loads(row["source_record_json"] or "{}")
                    trail = raw.get("categories") or []
                    if not isinstance(trail, list) or len(trail) < 2:
                        skipped += 1
                        continue
                    trail = [str(x).strip() for x in trail if isinstance(x, str) and x.strip()]
                    if len(trail) < 2:
                        skipped += 1
                        continue
                    # The source bucket remains authoritative even when main_category differs.
                    topic = trail[1]
                    group = groups[topic]
                    group["count"] += 1
                    if len(trail) > 2:
                        group["children"][trail[2]] += 1
                    brand = str(row["brand"] or "").strip()
                    if brand:
                        group["brands"][brand] += 1
                    price = row["price"]
                    if price is not None:
                        price = float(price)
                        if math.isfinite(price) and 0 <= price < 1e10:
                            group["prices"].append(price)
                            if brand:
                                group["brand_prices"][brand].append(price)
                except (ValueError, TypeError, AttributeError):
                    skipped += 1
        sources.append({"category": category, "sha256": checksum,
                        "rows": parquet.metadata.num_rows, "missing_path_rows": skipped})
        selected = sorted(groups.items(), key=lambda x: (-x[1]["count"], x[0].casefold()))
        for topic, group in [(k, v) for k, v in selected if v["count"] >= minimum][:per_category]:
            prices = group["prices"]
            edges = price_edges(prices)
            brands = [k for k, _ in sorted(group["brands"].items(), key=lambda x: (-x[1], x[0]))[:8]]
            key = [category, topic]
            anchors.append({
                "anchor_id": digest(key)[:12], "source_category": category,
                "topic": topic, "product_count": group["count"],
                "children": [k for k, _ in sorted(group["children"].items(), key=lambda x: (-x[1], x[0]))[:8]],
                "brands": brands,
                "brand_price_edges_cents": {b: price_edges(group["brand_prices"][b]) for b in brands
                                            if group["brand_prices"].get(b)},
                "priced_products": len(prices), "price_edges_cents": edges,
            })
    snapshot = {"version": 1, "source": "pilot-product-parquet", "sources": sources,
                "selection": {"per_category": per_category, "minimum_products": minimum},
                "anchors": anchors}
    snapshot["sha256"] = digest(snapshot)
    return snapshot


def load_snapshot(path):
    snapshot = json.loads(Path(path).read_text(encoding="utf-8"))
    expected = snapshot.get("sha256")
    body = {k: v for k, v in snapshot.items() if k != "sha256"}
    if snapshot.get("version") != 1 or digest(body) != expected or not snapshot.get("anchors"):
        raise ValueError("Invalid or modified catalogue snapshot")
    return snapshot


def select_anchors(snapshot, count):
    if count < 1:
        raise ValueError("Anchor count must be positive")
    groups = defaultdict(list)
    for anchor in snapshot["anchors"]:
        groups[anchor["source_category"]].append(anchor)
    return [anchor for category in sorted(groups) for anchor in groups[category][:count]]


def main():
    parser = argparse.ArgumentParser(description="Build catalogue anchor snapshot")
    parser.add_argument("--root", type=Path, default=Path("data/v1"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--categories", nargs="+", default=list(PILOT))
    parser.add_argument("--per-category", type=int, default=12)
    parser.add_argument("--minimum", type=int, default=25)
    args = parser.parse_args()
    if args.per_category < 1 or args.minimum < 1:
        parser.error("Counts must be positive")
    snapshot = build_snapshot(args.root, args.categories, args.per_category, args.minimum)
    if not snapshot["anchors"]:
        parser.error("No anchors found")
    atomic_json(args.output, snapshot)
    print(f"Saved {len(snapshot['anchors'])} anchors to {args.output}")


if __name__ == "__main__":
    main()
