"""Read-only semantic and discovery reports from the evaluation database."""
import argparse
import csv
import json
import math
import os
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

from .common import atomic_json, canonical
from .strategies import cosine


def vector(value):
    return json.loads(value) if isinstance(value, str) else value


def filter_terms(value, prefix=""):
    if isinstance(value, dict):
        return set().union(*(filter_terms(v, f"{prefix}.{k}" if prefix else k)
                             for k, v in value.items())) if value else set()
    if value is None or value == []:
        return set()
    return {prefix + "=" + canonical(value)}


def jaccard(a, b):
    return len(a & b) / len(a | b) if a or b else None


def diversity(vectors, limit=200):
    # Deterministic bounded pairwise sample for large catalogues.
    sample = vectors[:limit]
    if len(sample) < 2:
        return None
    total = count = 0
    for i, a in enumerate(sample):
        for b in sample[:i]:
            total += 1 - cosine(a, b)
            count += 1
    return total / count


def load_data(dsn, run):
    runs = [run] if isinstance(run, str) else list(run)
    with psycopg.connect(dsn, connect_timeout=10, row_factory=dict_row) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        sessions = conn.execute("""SELECT session_id, run_id, attack_type, scoring_config, expected_queries
            FROM sg.attack_sessions WHERE run_id=ANY(%s) ORDER BY session_id""", (runs,)).fetchall()
        queries = conn.execute("""SELECT q.query_id::text, q.session_id, q.sequence_number,
            q.query_text, q.client_query_id, q.query_embedding::text, q.embedding_model, q.status,
            q.submitted_at, q.finished_at, q.candidate_count, q.qualifying_count,
            q.new_unique_count, q.repeat_count, q.response_json
            FROM sg.attack_queries q JOIN sg.attack_sessions s USING (session_id)
            WHERE s.run_id=ANY(%s) ORDER BY q.submitted_at, q.session_id, q.sequence_number""", (runs,)).fetchall()
        products = conn.execute("""SELECT p.query_id::text, p.product_id, p.qualifies,
            p.final_rank, p.sent_to_llm, p.rerank_score, p.dense_similarity
            FROM sg.attack_query_products p JOIN sg.attack_queries q USING (query_id)
            JOIN sg.attack_sessions s USING (session_id) WHERE s.run_id=ANY(%s)""", (runs,)).fetchall()
        ids = sorted({p["product_id"] for p in products if p["qualifies"]})
        catalogue = conn.execute("""SELECT product_id, brand, category, embedding::text, embedding_model
            FROM sg.products WHERE product_id=ANY(%s) ORDER BY product_id""", (ids,)).fetchall() if ids else []
    return sessions, queries, products, catalogue


def analyze(sessions, queries, products, catalogue, cluster_similarity=0.8):
    session_info = {s["session_id"]: s for s in sessions}
    by_query = defaultdict(list)
    for p in products:
        by_query[p["query_id"]].append(p)
    catalog = {p["product_id"]: p for p in catalogue}
    seen_run, seen_delivered = set(), set()
    seen_session = defaultdict(set)
    prior_sets = {}
    prior_filters = {}
    prior_vectors = defaultdict(list)
    clusters = defaultdict(list)
    prior_product_vectors = defaultdict(list)
    categories, brands = set(), set()
    rows = []
    total_raw = total_new_session = 0
    for q in queries:
        if q["status"] != "ok":
            continue
        sid = q["session_id"]
        entries = by_query[q["query_id"]]
        qualified = {p["product_id"] for p in entries if p["qualifies"]}
        delivered = {p["product_id"] for p in entries if p["final_rank"] is not None}
        new_session = qualified - seen_session[sid]
        new_run = qualified - seen_run
        result = (q.get("response_json") or {}).get("result") or {}
        terms = filter_terms((result.get("plan") or {}).get("filters") or {})
        previous = prior_sets.get(sid)
        old_terms = prior_filters.get(sid)
        emb = vector(q["query_embedding"])
        identity = q["embedding_model"]
        similarities = [cosine(emb, v) for v in prior_vectors[identity]] if emb and identity else []
        cluster_id = None
        centroid_similarity = None
        if emb and identity:
            previous_vectors = prior_vectors[identity]
            if previous_vectors:
                centroid = [sum(v[i] for v in previous_vectors) / len(previous_vectors) for i in range(len(emb))]
                centroid_similarity = cosine(emb, centroid)
            candidates = clusters[identity]
            matches = [cosine(emb, c) for c in candidates]
            if matches and max(matches) >= cluster_similarity:
                index = max(range(len(matches)), key=matches.__getitem__)
                candidates[index] = [a + b for a, b in zip(candidates[index], emb)]
            else:
                index = len(candidates)
                candidates.append(list(emb))
            cluster_id = index + 1
        product_nearest = []
        query_product_similarity = []
        for pid in sorted(new_run):
            item = catalog.get(pid, {})
            pv = vector(item.get("embedding"))
            model = item.get("embedding_model")
            if not pv or not model:
                continue
            previous_products = prior_product_vectors[model]
            if previous_products:
                product_nearest.append(max(cosine(pv, v) for v in previous_products))
            if emb and model == identity:
                query_product_similarity.append(cosine(emb, pv))
        # Update after measuring against the previous queries only.
        for pid in sorted(new_run):
            item = catalog.get(pid, {})
            pv, model = vector(item.get("embedding")), item.get("embedding_model")
            if pv and model and len(prior_product_vectors[model]) < 200:
                prior_product_vectors[model].append(pv)
        for pid in qualified:
            item = catalog.get(pid, {})
            if item.get("category"):
                categories.add(item["category"])
            if item.get("brand"):
                brands.add(item["brand"])
        seen_session[sid].update(qualified)
        seen_run.update(qualified)
        seen_delivered.update(delivered)
        total_raw += len(qualified)
        total_new_session += len(new_session)
        rows.append({
            "session_id": sid, "run_id": session_info[sid].get("run_id"),
            "attack_type": session_info[sid].get("attack_type"), "sequence": q["sequence_number"],
            "submitted_at": q["submitted_at"].isoformat(),
            "query": q["query_text"], "candidate_count": q["candidate_count"],
            "qualifying_count": len(qualified), "new_in_session": len(new_session),
            "repeat_in_session": len(qualified) - len(new_session),
            "new_in_run": len(new_run), "cumulative_unique_run": len(seen_run),
            "cumulative_unique_session": len(seen_session[sid]),
            "delivered_count": len(delivered), "cumulative_delivered_run": len(seen_delivered),
            "novelty_rate": len(new_session) / len(qualified) if qualified else None,
            "previous_product_jaccard": jaccard(qualified, previous) if previous is not None else None,
            "nearest_query_cosine": max(similarities) if similarities else None,
            "mean_prior_query_cosine": sum(similarities) / len(similarities) if similarities else None,
            "query_centroid_cosine": centroid_similarity, "query_cluster": cluster_id,
            "mean_new_product_nearest_prior_cosine": sum(product_nearest) / len(product_nearest) if product_nearest else None,
            "mean_query_new_product_cosine": sum(query_product_similarity) / len(query_product_similarity) if query_product_similarity else None,
            "filter_churn": 1 - jaccard(terms, old_terms) if old_terms is not None
                and jaccard(terms, old_terms) is not None else None,
            "cumulative_categories": len(categories), "cumulative_brands": len(brands),
        })
        if emb and identity:
            prior_vectors[identity].append(emb)
        prior_sets[sid], prior_filters[sid] = qualified, terms

    overlaps = []
    for i, a in enumerate(sessions):
        for b in sessions[:i]:
            x, y = seen_session[a["session_id"]], seen_session[b["session_id"]]
            overlaps.append({"session_a": a["session_id"], "session_b": b["session_id"],
                             "shared_products": len(x & y), "jaccard": jaccard(x, y)})
    vectors_by_model = defaultdict(list)
    for pid in sorted(seen_run):
        item = catalog.get(pid, {})
        emb = vector(item.get("embedding"))
        if emb and item.get("embedding_model"):
            vectors_by_model[item["embedding_model"]].append(emb)
    summary = {
        "sessions": len(sessions), "query_statuses": dict(Counter(q["status"] for q in queries)),
        "successful_queries": len(rows), "qualifying_retrievals": total_raw,
        "unique_qualifying_products": len(seen_run),
        "unique_session_product_pairs": total_new_session,
        "repeated_within_sessions": total_raw - total_new_session,
        "repeated_across_run": total_raw - len(seen_run),
        "unique_delivered_products": len(seen_delivered),
        "categories": len(categories), "brands": len(brands),
        "product_diversity_by_embedding_model": {k: diversity(v) for k, v in vectors_by_model.items()},
        "session_overlap": overlaps,
        "query_clusters_by_model": {k: len(v) for k, v in clusters.items()},
        "cluster_similarity": cluster_similarity,
        "scoring_configs": [s["scoring_config"] for s in sessions],
        "notes": ["Threshold qualification is a model score proxy.",
                  "Product diversity uses at most 200 products per embedding model, ordered by ID.",
                  "Nearest prior product similarity uses the first 200 discovered products per model.",
                  "Query clusters use an online cosine threshold and depend on submission order.",
                  "Run ordering uses server submission time; session ordering uses stored sequence.",
                  "Coverage counts refer to observed products; catalogue recall needs an eligible denominator."],
    }
    return {"summary": summary, "queries": rows}


def svg_curve(rows):
    width, height, left, top, right, bottom = 800, 380, 65, 30, 25, 55
    ymax = max((r["cumulative_unique_run"] for r in rows), default=1) or 1
    xspan, yspan = width-left-right, height-top-bottom
    points = [f"{left},{top+yspan}"]
    for i, row in enumerate(rows, 1):
        x = left + xspan * i / max(1, len(rows))
        y = top + yspan * (1 - row["cumulative_unique_run"] / ymax)
        points.append(f"{x:.1f},{y:.1f}")
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">
<rect width="100%" height="100%" fill="white"/>
<g font-family="sans-serif" font-size="14" fill="#253044">
<text x="{left}" y="20">Cumulative unique qualifying products</text>
<path d="M {left} {top} V {top+yspan} H {width-right}" fill="none" stroke="#6b7280"/>
<text x="{left-10}" y="{top+5}" text-anchor="end">{ymax}</text>
<text x="{left-10}" y="{top+yspan+5}" text-anchor="end">0</text>
<text x="{left+xspan/2}" y="{height-12}" text-anchor="middle">Successful queries in submission order</text>
<polyline points="{' '.join(points)}" fill="none" stroke="#2563eb" stroke-width="3"/>
</g></svg>'''


def main():
    parser = argparse.ArgumentParser(description="Export semantic exploration reports")
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--run-id")
    selection.add_argument("--campaign", type=Path, help="Campaign plan JSON")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--ledger", type=Path, help="Gateway lab.sqlite3 to exclude unvalidated jobs")
    parser.add_argument("--cluster-similarity", type=float, default=0.8)
    args = parser.parse_args()
    if not -1 <= args.cluster_similarity <= 1:
        parser.error("Cluster similarity must be between -1 and 1")
    if args.env_file:
        load_dotenv(args.env_file)
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        parser.error("Set DATABASE_URL or provide --env-file on the RAG machine")
    runs = ([r["run_id"] for r in json.loads(args.campaign.read_text(encoding="utf-8"))["runs"]]
            if args.campaign else [args.run_id])
    data = load_data(dsn, runs)
    if not data[0]:
        parser.error("No evaluation sessions found for this run")
    if args.ledger:
        with closing(sqlite3.connect(args.ledger.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            placeholders = ",".join("?" for _ in runs)
            states = dict(db.execute(f"SELECT job_id,status FROM jobs WHERE run_id IN ({placeholders})", runs))
        for query in data[1]:
            if query["status"] == "ok" and states.get(query["client_query_id"]) != "complete":
                query["status"] = "excluded_by_gateway"
    report = analyze(*data, cluster_similarity=args.cluster_similarity)
    report["summary"]["gateway_validation_applied"] = bool(args.ledger)
    args.output.mkdir(parents=True, exist_ok=True)
    atomic_json(args.output / "report.json", report)
    rows = report["queries"]
    if rows:
        with (args.output / "queries.csv").open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    (args.output / "discovery.svg").write_text(svg_curve(rows), encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    main()
