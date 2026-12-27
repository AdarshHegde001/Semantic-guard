"""Session classification from a fixed prefix of observed RAG queries."""
from __future__ import annotations

import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import sklearn
from sklearn.dummy import DummyClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, balanced_accuracy_score, classification_report, confusion_matrix, f1_score
from sklearn.model_selection import LeaveOneGroupOut
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from attack_analysis import ATTACKS, canonical, cosine, load_processed, read_json

FEATURES = (
    "unique_qualified", "novelty_rate", "mean_qualifying", "mean_previous_jaccard",
    "mean_semantic_step", "start_end_distance", "mean_nearest_prior_cosine",
    "repeated_text_rate", "mean_query_words", "mean_rerank_score",
    "returned_brands", "returned_category_paths",
)
SCHEMA_VERSION = 1


def build_features(tables, window=15, session_ids=None):
    """Extract features using only queries 1..window. Labels are not inputs."""
    if window < 2:
        raise ValueError("A window of at least two queries is required")
    queries = tables["queries"]
    if session_ids is not None:
        queries = queries[queries.session_id.isin(session_ids)]
    candidates = tables["candidates"]
    qualified = candidates[candidates.qualifies].groupby("query_id").product_id.agg(set).to_dict()
    scores = pd.to_numeric(candidates.rerank_score, errors="coerce")
    score_means = scores.groupby(candidates.query_id).mean().to_dict()
    returned = {qid: group for qid, group in tables["returned_products"].groupby("query_id")}
    embeddings = tables["embeddings"]
    rows, excluded = [], []
    for sid, group in queries.groupby("session_id", sort=True):
        prefix = group[group.sequence_number.between(1, window)].sort_values("sequence_number")
        if (len(prefix) != window or list(prefix.sequence_number) != list(range(1, window + 1))
                or not prefix.status.eq("ok").all()):
            excluded.append({"session_id": sid, "reason": "incomplete or failed prefix"})
            continue
        vectors = [embeddings.get(qid) for qid in prefix.query_id]
        if any(v is None for v in vectors) or len({v[0] for v in vectors}) != 1:
            excluded.append({"session_id": sid, "reason": "missing or mixed embeddings"})
            continue
        model_name = vectors[0][0]
        vectors = [v[1] for v in vectors]
        seen, seen_text, brands, paths = set(), set(), set(), set()
        counts, overlaps, steps, nearest, words, reranks = [], [], [], [], [], []
        repeated_text = 0
        previous = None
        for i, q in enumerate(prefix.itertuples()):
            products = qualified.get(q.query_id, set())
            counts.append(len(products))
            seen.update(products)
            if previous is not None:
                union = products | previous
                if union:
                    overlaps.append(len(products & previous) / len(union))
            previous = products
            if i:
                steps.append(1 - cosine(vectors[i], vectors[i - 1]))
                nearest.append(max(cosine(vectors[i], v) for v in vectors[:i]))
            text = " ".join(str(q.query_text).casefold().split())
            repeated_text += text in seen_text
            seen_text.add(text)
            words.append(len(text.split()))
            reranks.append(score_means.get(q.query_id, np.nan))
            for p in returned.get(q.query_id, pd.DataFrame()).itertuples():
                brand = str(p.brand or "").strip().casefold()
                path = read_json(p.category_path, [])
                if brand:
                    brands.add(brand)
                if path:
                    paths.add(canonical(path))
        total = sum(counts)
        rows.append({"session_id": sid, "window": window, "embedding_model": model_name,
                     "unique_qualified": len(seen), "novelty_rate": len(seen) / total if total else np.nan,
                     "mean_qualifying": np.mean(counts),
                     "mean_previous_jaccard": np.mean(overlaps) if overlaps else np.nan,
                     "mean_semantic_step": np.mean(steps),
                     "start_end_distance": 1 - cosine(vectors[0], vectors[-1]),
                     "mean_nearest_prior_cosine": np.mean(nearest),
                     "repeated_text_rate": repeated_text / window, "mean_query_words": np.mean(words),
                     "mean_rerank_score": pd.Series(reranks, dtype=float).mean(),
                     "returned_brands": len(brands), "returned_category_paths": len(paths)})
    return pd.DataFrame(rows), pd.DataFrame(excluded, columns=["session_id", "reason"])


def labelled_dataset(tables, window):
    sessions = tables["sessions"]
    eligible = sessions[sessions.attack_type.isin(ATTACKS)]
    features, excluded = build_features(tables, window, set(eligible.session_id))
    if features.empty:
        raise ValueError("No sessions meet the requested window")
    dataset = features.merge(eligible[["session_id", "attack_type", "anchor_id", "campaign_id", "threshold"]],
                             on="session_id", validate="one_to_one")
    if (dataset.anchor_id == "").any():
        raise ValueError("Every training session needs an anchor ID for grouped evaluation")
    return dataset.sort_values(["attack_type", "session_id"]).reset_index(drop=True), excluded


def new_pipeline():
    # All preprocessing is fitted inside each training fold.
    return make_pipeline(SimpleImputer(strategy="median", keep_empty_features=True), StandardScaler(),
                         LogisticRegression(C=0.1, class_weight="balanced", max_iter=2000, random_state=42))


def evaluate(dataset):
    if set(dataset.attack_type) != set(ATTACKS):
        raise ValueError("All four attack classes are required")
    x = dataset.loc[:, list(FEATURES)]
    y = dataset.attack_type
    groups = dataset.anchor_id
    predictions = []
    for fold, (train, test) in enumerate(LeaveOneGroupOut().split(x, y, groups)):
        if set(y.iloc[train]) != set(ATTACKS):
            raise ValueError("A held-out anchor removes an entire class from training")
        model = new_pipeline().fit(x.iloc[train], y.iloc[train])
        baseline = DummyClassifier(strategy="uniform", random_state=42 + fold).fit(x.iloc[train], y.iloc[train])
        pred = model.predict(x.iloc[test])
        probs = model.predict_proba(x.iloc[test])
        dummy = baseline.predict(x.iloc[test])
        for j, idx in enumerate(test):
            row = {"session_id": dataset.iloc[idx].session_id, "anchor_id": groups.iloc[idx],
                   "actual": y.iloc[idx], "predicted": pred[j], "baseline": dummy[j]}
            row.update({f"prob_{label}": probs[j, k] for k, label in enumerate(model.classes_)})
            predictions.append(row)
    oof = pd.DataFrame(predictions)
    scores = {}
    for key in ("predicted", "baseline"):
        scores[key] = {"accuracy": accuracy_score(oof.actual, oof[key]),
                       "balanced_accuracy": balanced_accuracy_score(oof.actual, oof[key]),
                       "macro_f1": f1_score(oof.actual, oof[key], labels=list(ATTACKS), average="macro",
                                            zero_division=0)}
    report = classification_report(oof.actual, oof.predicted, labels=list(ATTACKS),
                                   output_dict=True, zero_division=0)
    matrix = confusion_matrix(oof.actual, oof.predicted, labels=list(ATTACKS))
    return oof, scores, report, matrix


def fit_and_save(dataset, window, output):
    if dataset.embedding_model.nunique() != 1 or dataset.threshold.nunique() != 1:
        raise ValueError("Train separately for each embedding model and score threshold")
    model = new_pipeline().fit(dataset.loc[:, list(FEATURES)], dataset.attack_type)
    output.mkdir(parents=True, exist_ok=True)
    bundle = {"pipeline": model, "features": list(FEATURES), "window": window,
              "schema_version": SCHEMA_VERSION, "embedding_model": dataset.embedding_model.iloc[0],
              "threshold": float(dataset.threshold.iloc[0]), "sklearn_version": sklearn.__version__}
    joblib.dump(bundle, output / f"attack_classifier_{window}.joblib")
    return bundle


def predict_session(bundle, tables, session_id):
    """Classify a session without using its attack label."""
    features, excluded = build_features(tables, bundle["window"], {session_id})
    if features.empty:
        reason = excluded.reason.iloc[0] if len(excluded) else "unknown session"
        raise ValueError(f"Cannot classify session: {reason}")
    if features.embedding_model.iloc[0] != bundle["embedding_model"]:
        raise ValueError("Embedding model differs from training")
    thresholds = tables["queries"].loc[tables["queries"].session_id == session_id, "threshold"].unique()
    if len(thresholds) != 1 or not np.isclose(float(thresholds[0]), bundle["threshold"]):
        raise ValueError("Reranker threshold differs from training")
    x = features.loc[:, bundle["features"]]
    pipeline = bundle["pipeline"]
    return {"prediction": pipeline.predict(x)[0],
            "probabilities": dict(zip(pipeline.classes_, pipeline.predict_proba(x)[0].tolist()))}
