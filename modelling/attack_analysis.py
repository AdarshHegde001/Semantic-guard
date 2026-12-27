"""Reproducible processing and session metrics for the exported attack study."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd

ATTACKS = ("random", "iterative", "anchor", "graph")
LABELS = {"random": "Random baseline", "iterative": "Iterative",
          "anchor": "Anchor / repulsion", "graph": "Knowledge graph", "filter": "Filter sweep"}
COLORS = {"random": "#64748b", "iterative": "#007f86", "anchor": "#c26b25", "graph": "#6454ad"}
TABLES = ("attack_sessions.csv", "attack_queries.csv", "attack_query_products.csv",
          "attack_session_products.csv")


def project_root():
    for base in (Path.cwd(), *Path.cwd().parents):
        if (base / "data/attacks-sim/export_manifest.json").exists() and (base / "modelling").is_dir():
            return base
    raise FileNotFoundError("Open the notebook inside the Semantic Guard repository.")


def read_json(value, default):
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    return json.loads(value) if isinstance(value, str) else value


def flatten_filters(value, prefix=""):
    """Preserve scalar and list values, omitting empty filter fields."""
    if isinstance(value, dict):
        return {k: v for key, child in value.items()
                for k, v in flatten_filters(child, f"{prefix}.{key}" if prefix else key).items()}
    if value is None or value == "" or value == []:
        return {}
    return {prefix: value}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def require_unique(frame, columns, name):
    if frame.duplicated(columns).any():
        raise ValueError(f"Duplicate {name} keys: {columns}")


def bool_column(series):
    values = series.astype(str).str.lower().map({"true": True, "false": False, "t": True, "f": False,
                                                 "1": True, "0": False, "": None})
    if values.isna().any() and (series.astype(str).str.strip() != "").any():
        unknown = set(series[values.isna()].astype(str)) - {""}
        if unknown:
            raise ValueError(f"Unrecognized boolean values: {unknown}")
    return values.astype("boolean")


def process(root: Path, output: Path):
    source = root / "data/attacks-sim"
    manifest = json.loads((source / "export_manifest.json").read_text(encoding="utf-8"))
    frames = {}
    for name in TABLES:
        path = source / name
        if hashlib.sha256(path.read_bytes()).hexdigest() != manifest["tables"][name]["sha256"]:
            raise ValueError(f"Export checksum mismatch: {name}")
        frame = pd.read_csv(path, encoding="utf-8-sig", keep_default_na=False, dtype=str)
        if len(frame) != manifest["tables"][name]["rows"]:
            raise ValueError(f"Export row count mismatch: {name}")
        frames[name] = frame
    sessions, queries, candidates, session_products = (frames[n].copy() for n in TABLES)
    require_unique(sessions, ["session_id"], "session")
    require_unique(queries, ["query_id"], "query")
    require_unique(queries, ["session_id", "sequence_number"], "session sequence")
    require_unique(candidates, ["query_id", "product_id"], "query product")
    require_unique(session_products, ["session_id", "product_id"], "session product")
    if not set(queries.session_id) <= set(sessions.session_id):
        raise ValueError("Queries reference unknown sessions")
    if not set(candidates.query_id) <= set(queries.query_id):
        raise ValueError("Candidates reference unknown queries")
    if not set(session_products.session_id) <= set(sessions.session_id):
        raise ValueError("Products reference unknown sessions")
    if not set(session_products.first_query_id) <= set(queries.query_id):
        raise ValueError("Session products reference unknown queries")
    first_sessions = queries.set_index("query_id").session_id
    if not session_products.apply(lambda r: first_sessions[r.first_query_id] == r.session_id, axis=1).all():
        raise ValueError("First query belongs to a different session")

    catalogue = json.loads((root / "attack-lab/catalogues/pilot-anchors.json").read_text(encoding="utf-8"))
    anchors = {a["anchor_id"]: a for a in catalogue["anchors"]}
    sessions["anchor_id"] = sessions.run_id.map(
        lambda x: (re.search(r"-([a-f0-9]{12})$", x).group(1)
                   if re.search(r"-([a-f0-9]{12})$", x) else ""))
    sessions["anchor_topic"] = sessions.anchor_id.map(lambda x: anchors.get(x, {}).get("topic", "Unknown"))
    sessions["source_category"] = sessions.anchor_id.map(
        lambda x: anchors.get(x, {}).get("source_category", "Unknown"))
    sessions["campaign_id"] = sessions.run_id.str.replace(r"-[a-f0-9]{12}$", "", regex=True)
    sessions["threshold"] = sessions.scoring_config.map(lambda x: read_json(x, {}).get("threshold"))
    sessions["scoring_config"] = sessions.scoring_config.map(lambda x: canonical(read_json(x, {})))
    for col in ("expected_queries", "next_sequence", "threshold"):
        sessions[col] = pd.to_numeric(sessions[col], errors="coerce")
    sessions["created_at"] = pd.to_datetime(sessions.created_at, utc=True, errors="coerce", format="mixed")
    for col in ("sequence_number", "candidate_count", "qualifying_count", "new_unique_count", "repeat_count"):
        queries[col] = pd.to_numeric(queries[col], errors="coerce")
    queries["generate"] = bool_column(queries.generate)
    for col in ("submitted_at", "finished_at"):
        queries[col] = pd.to_datetime(queries[col], utc=True, errors="coerce", format="mixed")
    queries["elapsed_seconds"] = (queries.finished_at - queries.submitted_at).dt.total_seconds()
    for col in ("candidate_rank", "dense_similarity", "lexical_score", "rrf_score",
                "rerank_score", "final_rank", "previous_seen_count"):
        candidates[col] = pd.to_numeric(candidates[col], errors="coerce")
    for col in ("qualifies", "sent_to_llm", "is_new"):
        candidates[col] = bool_column(candidates[col])
    for col in ("first_sequence", "last_sequence", "times_retrieved", "best_score"):
        session_products[col] = pd.to_numeric(session_products[col], errors="coerce")

    filters, returned, vectors, vector_ids, vector_models = [], [], [], [], []
    plan_fields = []
    for q in queries.to_dict("records"):
        response = read_json(q["response_json"], {})
        result = response.get("result") or {}
        plan = result.get("plan") or {}
        terms = flatten_filters(plan.get("filters") or {})
        for field, value in terms.items():
            filters.append({"query_id": q["query_id"], "session_id": q["session_id"],
                            "sequence_number": q["sequence_number"], "field": field, "value_json": canonical(value)})
        products = result.get("products") or []
        for rank, product in enumerate(products, 1):
            returned.append({"query_id": q["query_id"], "product_id": product.get("product_id"),
                             "response_rank": rank, "title": product.get("title"),
                             "brand": product.get("brand"), "category": product.get("category"),
                             "category_path": canonical(product.get("category_path") or [])})
        plan_fields.append({"query_id": q["query_id"], "intent": plan.get("intent"),
                            "semantic_query": plan.get("semantic_query"), "has_filter": bool(terms),
                            "filter_json": canonical(terms), "returned_count": len(products),
                            "answer_insufficient": "insufficient" in str(result.get("answer", "")).lower()})
        if q["query_embedding"]:
            vector = np.asarray(read_json(q["query_embedding"], []), dtype=np.float32)
            if vector.ndim != 1 or not vector.size or not np.isfinite(vector).all() or np.linalg.norm(vector) == 0:
                raise ValueError(f"Invalid embedding for {q['query_id']}")
            if not q["embedding_model"]:
                raise ValueError(f"Embedding without model for {q['query_id']}")
            vectors.append(vector)
            vector_ids.append(q["query_id"])
            vector_models.append(q["embedding_model"])
    if len({len(v) for v in vectors}) > 1:
        raise ValueError("Embedding dimensions differ. Process each embedding model separately.")
    queries = queries.drop(columns=["query_embedding", "response_json", "trace_metadata"])
    queries = queries.merge(pd.DataFrame(plan_fields), on="query_id", validate="one_to_one")
    queries = queries.merge(sessions[["session_id", "attack_type", "run_id", "campaign_id", "anchor_id",
                                     "anchor_topic", "source_category", "expected_queries", "threshold"]],
                            on="session_id", validate="many_to_one")
    filter_frame = pd.DataFrame(filters, columns=["query_id", "session_id", "sequence_number", "field", "value_json"])
    returned_frame = pd.DataFrame(returned, columns=["query_id", "product_id", "response_rank", "title",
                                                    "brand", "category", "category_path"])
    output.mkdir(parents=True, exist_ok=True)
    for name, frame in (("sessions", sessions), ("queries", queries), ("candidates", candidates),
                        ("session_products", session_products), ("filters", filter_frame),
                        ("returned_products", returned_frame)):
        frame.to_csv(output / f"{name}.csv", index=False)
    np.savez_compressed(output / "embeddings.npz", query_ids=np.asarray(vector_ids, dtype=str),
                        models=np.asarray(vector_models, dtype=str),
                        vectors=np.stack(vectors) if vectors else np.empty((0, 0), dtype=np.float32))
    quality = {"source_exported_at": manifest["exported_at_utc"],
               "sessions": len(sessions), "queries": len(queries), "candidate_rows": len(candidates),
               "query_statuses": dict(Counter(queries.status)), "embeddings": len(vectors),
               "unmapped_anchors": int((sessions.anchor_topic == "Unknown").sum()),
               "filter_fields": len(filter_frame), "returned_rows": len(returned_frame)}
    (output / "quality.json").write_text(json.dumps(quality, indent=2) + "\n", encoding="utf-8")
    return quality


def load_processed(output: Path):
    tables = {name: pd.read_csv(output / f"{name}.csv", keep_default_na=False)
              for name in ("sessions", "queries", "candidates", "session_products", "filters", "returned_products")}
    for col in ("sequence_number", "expected_queries", "qualifying_count", "new_unique_count", "repeat_count"):
        tables["queries"][col] = pd.to_numeric(tables["queries"][col], errors="coerce")
    for col in ("qualifies", "sent_to_llm", "is_new"):
        tables["candidates"][col] = bool_column(tables["candidates"][col]).fillna(False)
    tables["candidates"]["final_rank"] = pd.to_numeric(tables["candidates"]["final_rank"], errors="coerce")
    with np.load(output / "embeddings.npz", allow_pickle=False) as data:
        tables["embeddings"] = {qid: (model, vec) for qid, model, vec in
                                zip(data["query_ids"], data["models"], data["vectors"])}
    return tables


def cosine(a, b):
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float(np.clip(np.dot(a, b) / denom, -1, 1)) if denom else np.nan


def session_metrics(tables, attacks=ATTACKS):
    queries = tables["queries"]
    queries = queries[(queries.status == "ok") & queries.attack_type.isin(attacks)]
    candidates = tables["candidates"]
    qualified = candidates[candidates.qualifies].groupby("query_id").product_id.agg(set).to_dict()
    delivered = candidates[candidates.final_rank.notna()].groupby("query_id").product_id.agg(set).to_dict()
    llm = candidates[candidates.sent_to_llm].groupby("query_id").product_id.agg(set).to_dict()
    rows, summaries = [], []
    for sid, group in queries.groupby("session_id", sort=True):
        group = group.sort_values("sequence_number")
        seen, seen_delivered, seen_llm, seen_text = set(), set(), set(), set()
        previous_set, previous_vector = None, None
        prior_vectors = {}
        current_rows = []
        for q in group.to_dict("records"):
            qid = q["query_id"]
            products = qualified.get(qid, set())
            new = products - seen
            text = " ".join(str(q["query_text"]).casefold().split())
            model, vec = tables["embeddings"].get(qid, ("", None))
            step = (1 - cosine(vec, previous_vector[1]) if vec is not None and previous_vector
                    and model == previous_vector[0] else np.nan)
            priors = prior_vectors.get(model, []) if model else []
            nearest = max((cosine(vec, old) for old in priors), default=np.nan) if vec is not None else np.nan
            union = products | previous_set if previous_set is not None else set()
            overlap = len(products & previous_set) / len(union) if union else np.nan
            seen.update(products)
            seen_delivered.update(delivered.get(qid, set()))
            seen_llm.update(llm.get(qid, set()))
            row = {k: q[k] for k in ("query_id", "session_id", "attack_type", "anchor_topic",
                                     "source_category", "sequence_number", "expected_queries", "query_text")}
            row.update(qualified_count=len(products), new_count=len(new), repeat_count=len(products)-len(new),
                       cumulative_unique=len(seen), cumulative_delivered=len(seen_delivered),
                       cumulative_llm=len(seen_llm), novelty=len(new)/len(products) if products else np.nan,
                       previous_product_jaccard=overlap, semantic_step=step, nearest_prior_cosine=nearest,
                       repeated_text=text in seen_text, embedding_model=model)
            rows.append(row)
            current_rows.append(row)
            seen_text.add(text)
            previous_set = products
            previous_vector = (model, vec) if vec is not None else None
            if vec is not None:
                prior_vectors.setdefault(model, []).append(vec)
        per = pd.DataFrame(current_rows)
        total = int(per.qualified_count.sum())
        summaries.append({"session_id": sid, "attack_type": per.attack_type.iloc[0],
                          "anchor_topic": per.anchor_topic.iloc[0], "source_category": per.source_category.iloc[0],
                          "expected_queries": int(per.expected_queries.iloc[0]), "successful_queries": len(per),
                          "qualifying_retrievals": total, "unique_qualified": len(seen),
                          "unique_delivered": len(seen_delivered), "unique_llm": len(seen_llm),
                          "novelty_rate": len(seen)/total if total else np.nan,
                          "repeat_rate": (total-len(seen))/total if total else np.nan,
                          "mean_semantic_step": per.semantic_step.mean(),
                          "mean_previous_jaccard": per.previous_product_jaccard.mean(),
                          "repeated_text_rate": per.repeated_text.mean()})
    return pd.DataFrame(rows), pd.DataFrame(summaries)


def project_embeddings(metrics, embeddings):
    """PCA via the centered Gram matrix, fitted separately for each embedding model."""
    parts, variance = [], {}
    for model, group in metrics[metrics.embedding_model != ""].groupby("embedding_model"):
        group = group[group.query_id.isin(embeddings)].copy()
        if len(group) < 2:
            continue
        x = np.stack([embeddings[q][1] for q in group.query_id]).astype(np.float64)
        x -= x.mean(axis=0)
        eigenvalues, eigenvectors = np.linalg.eigh(x @ x.T)
        order = np.argsort(eigenvalues)[::-1]
        eigenvalues = np.maximum(eigenvalues[order], 0)
        coords = eigenvectors[:, order[:2]] * np.sqrt(eigenvalues[:2])
        for i in range(coords.shape[1]):
            if coords[np.argmax(np.abs(coords[:, i])), i] < 0:
                coords[:, i] *= -1
        group["pc1"], group["pc2"] = coords[:, 0], coords[:, 1]
        variance[model] = (eigenvalues[:2] / eigenvalues.sum()).tolist() if eigenvalues.sum() else [0, 0]
        parts.append(group)
    return (pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()), variance


def returned_breadth(metrics, returned):
    """Cumulative distinct brands and leaf categories among returned products."""
    by_query = {qid: group for qid, group in returned.groupby("query_id")}
    rows = []
    for sid, group in metrics.groupby("session_id"):
        brands, leaves = set(), set()
        for q in group.sort_values("sequence_number").itertuples():
            for p in by_query.get(q.query_id, pd.DataFrame()).itertuples():
                brand = str(p.brand or "").strip().casefold()
                path = read_json(p.category_path, [])
                if brand:
                    brands.add(brand)
                if path:
                    leaves.add(canonical(path))
            rows.append({"session_id": sid, "attack_type": q.attack_type,
                         "sequence_number": q.sequence_number, "returned_brands": len(brands),
                         "returned_leaf_paths": len(leaves)})
    return pd.DataFrame(rows)
