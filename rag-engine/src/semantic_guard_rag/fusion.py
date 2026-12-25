def reciprocal_rank_fusion(lexical: list[dict], dense: list[dict], k: int = 60) -> list[dict]:
    if k < 1:
        raise ValueError("RRF constant must be positive")
    merged = {}
    for source, rows in (("lexical", lexical), ("dense", dense)):
        seen = set()
        for rank, row in enumerate(rows, 1):
            pid = row["product_id"]
            if pid in seen:
                continue
            seen.add(pid)
            entry = merged.setdefault(pid, {"product": row, "rrf_score": 0.0, "ranks": {}})
            entry["rrf_score"] += 1 / (k + rank)
            entry["ranks"][source] = rank
            for field in ("lexical_score", "distance"):
                if field in row:
                    entry[field] = row[field]
    return sorted(merged.values(), key=lambda item: (-item["rrf_score"], item["product"]["product_id"]))
