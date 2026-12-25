from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
import pyarrow.parquet as pq
from psycopg.types.json import Jsonb

from . import normalize

PRODUCT_COLUMNS = {
    "product_id", "parent_asin", "asin", "title", "main_category", "categories",
    "description", "features", "brand", "price", "average_rating", "rating_count",
    "details_json", "images_json", "videos_json", "source_record_json",
}
REVIEW_COLUMNS = {
    "review_id", "asin", "parent_asin", "rating", "title", "text", "timestamp",
    "verified_purchase", "helpful_vote", "source_record_json",
}
RELATIONSHIP_COLUMNS = {
    "source_product_id", "target_product_id", "relationship_type", "source_category",
    "target_in_sampled_catalogue",
}
PARQUET_FILES = ("products.parquet", "reviews.parquet", "relationships.parquet")


@dataclass(frozen=True)
class CategoryFiles:
    category: str
    directory: Path
    manifest: dict[str, Any]
    products: Path
    reviews: Path
    relationships: Path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read valid JSON from {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    return value


def _check_parquet(path: Path, required_columns: set[str], expected: dict[str, Any]) -> int:
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError(f"Missing or empty Parquet file: {path}")
    try:
        parquet = pq.ParquetFile(path)
        columns = set(parquet.schema_arrow.names)
        row_count = parquet.metadata.num_rows
    except Exception as exc:
        raise ValueError(f"Could not read Parquet file {path}: {exc}") from exc
    missing = sorted(required_columns - columns)
    if missing:
        raise ValueError(f"{path.name} is missing required columns: {missing}")
    declared_rows = expected.get("rows")
    if declared_rows is not None and row_count != declared_rows:
        raise ValueError(
            f"{path.name} has {row_count} rows; manifest declares {declared_rows}"
        )
    declared_size = expected.get("bytes")
    if declared_size is not None and path.stat().st_size != declared_size:
        raise ValueError(f"{path.name} byte size does not match its manifest")
    declared_hash = expected.get("sha256")
    if declared_hash and _sha256(path) != declared_hash:
        raise ValueError(f"{path.name} checksum does not match its manifest")
    return row_count


def inspect_category(directory: Path, expected_schema_version: str) -> CategoryFiles:
    directory = directory.expanduser().resolve()
    marker_path = directory / "COMPLETE.json"
    if not directory.is_dir():
        raise ValueError(f"Category directory does not exist: {directory}")
    if not _read_json(marker_path).get("completed"):
        raise ValueError(f"Category is not marked complete: {directory}")
    manifest = _read_json(directory / "dataset_manifest.json")
    category = manifest.get("category")
    if not isinstance(category, str) or not category:
        raise ValueError(f"Manifest has no category name: {directory}")
    if directory.name != category:
        raise ValueError(
            f"Folder name {directory.name!r} does not match manifest category {category!r}"
        )
    if not manifest.get("completed"):
        raise ValueError(f"Manifest is not marked complete: {directory}")
    if manifest.get("schema_version") != expected_schema_version:
        raise ValueError(
            f"{category}: schema version {manifest.get('schema_version')!r} does not match "
            f"configured version {expected_schema_version!r}"
        )
    declared = manifest.get("files")
    if not isinstance(declared, dict):
        raise ValueError(f"Manifest has no output file statistics: {directory}")

    files = {
        "products.parquet": directory / "products.parquet",
        "reviews.parquet": directory / "reviews.parquet",
        "relationships.parquet": directory / "relationships.parquet",
    }
    required = {
        "products.parquet": PRODUCT_COLUMNS,
        "reviews.parquet": REVIEW_COLUMNS,
        "relationships.parquet": RELATIONSHIP_COLUMNS,
    }
    row_counts: dict[str, int] = {}
    for name, path in files.items():
        if name not in declared:
            raise ValueError(f"Manifest has no statistics for {name}")
        row_counts[name] = _check_parquet(path, required[name], declared[name])

    expected_counts = {
        "products.parquet": manifest.get("actual_products_sampled"),
        "reviews.parquet": manifest.get("actual_reviews_sampled"),
        "relationships.parquet": manifest.get("actual_relationships_extracted"),
    }
    for name, count in expected_counts.items():
        if count is not None and row_counts[name] != count:
            raise ValueError(f"{name} row count disagrees with the category manifest")

    return CategoryFiles(
        category=category,
        directory=directory,
        manifest=manifest,
        products=files["products.parquet"],
        reviews=files["reviews.parquet"],
        relationships=files["relationships.parquet"],
    )


# Fixed column names only. No identifiers are derived from user input.
PRODUCT_FIELDS = ("product_id", "title", "brand", "category", "category_path", "description",
                  "features", "price", "currency", "availability", "specifications",
                  "numeric_attributes", "identifiers", "contextual_text", "source_record", "average_rating", "rating_count")
REVIEW_FIELDS = ("product_id", "review_id", "title", "review_text", "rating",
                 "verified_purchase", "created_at", "helpful_vote", "source_record")
JSON_FIELDS = {"category_path", "features", "specifications", "numeric_attributes", "source_record"}
MIGRATION_PATH = Path(__file__).resolve().parents[2] / "migrations" / "001_core.sql"


def ensure_schema(conn: psycopg.Connection) -> None:
    # Serialize migrations and imports across processes.
    conn.execute("SELECT pg_advisory_xact_lock(724193001)")
    extension = conn.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'").fetchone()
    if not extension:
        raise RuntimeError("Enable CREATE EXTENSION vector in the target database first.")
    exists = conn.execute("SELECT to_regclass('sg.schema_migrations')").fetchone()[0]
    if exists and conn.execute("SELECT 1 FROM sg.schema_migrations WHERE version='001_core'").fetchone():
        return
    conn.execute(MIGRATION_PATH.read_text(encoding="utf-8"), prepare=False)
    conn.execute("INSERT INTO sg.schema_migrations(version) VALUES ('001_core') ON CONFLICT DO NOTHING")


def _stage(conn, path, table, fields, transform, batch_size, category=None):
    columns = ", ".join(fields)
    conn.execute(f"CREATE TEMP TABLE {table} ON COMMIT DROP AS SELECT {columns} FROM sg.{ 'products' if table == 'stage_products' else 'reviews' } WITH NO DATA")
    count = 0
    with conn.cursor().copy(f"COPY {table} ({columns}) FROM STDIN") as copy:
        for batch in pq.ParquetFile(path).iter_batches(batch_size=batch_size):
            for row in batch.to_pylist():
                item = transform(row, category) if category is not None else transform(row)
                copy.write_row(tuple(Jsonb(item[k]) if k in JSON_FIELDS else item[k] for k in fields))
                count += 1
    return count


def _merge(conn, stage, table, fields, keys, content_changed):
    columns = ", ".join(fields)
    key_sql = ", ".join(keys)
    # Duplicate canonical keys in a snapshot are rejected before merging.
    duplicate = conn.execute(
        f"SELECT 1 FROM {stage} GROUP BY {key_sql} HAVING count(*) > 1 LIMIT 1"
    ).fetchone()
    if duplicate:
        raise ValueError(f"Duplicate keys in {stage}; category import rolled back")
    updates = [f"{field} = EXCLUDED.{field}" for field in fields if field not in keys]
    changed = " OR ".join(f"{table}.{field} IS DISTINCT FROM EXCLUDED.{field}" for field in content_changed)
    updates.extend([
        f"embedding = CASE WHEN {changed} THEN NULL ELSE {table}.embedding END",
        f"embedding_model = CASE WHEN {changed} THEN NULL ELSE {table}.embedding_model END",
    ])
    if table == "products":
        updates.append("updated_at = now()")
    conn.execute(
        f"INSERT INTO sg.{table} AS {table} ({columns}) SELECT {columns} FROM {stage} "
        f"ON CONFLICT ({key_sql}) DO UPDATE SET {', '.join(updates)}"
    )


def import_category(dsn: str, directory: Path, expected_schema_version: str = "1.0",
                    batch_size: int = 512, force: bool = False) -> dict:
    files = inspect_category(directory, expected_schema_version)
    category = files.category
    with psycopg.connect(dsn) as conn:
        ensure_schema(conn)
        previous = conn.execute("SELECT manifest FROM sg.ingestion_runs WHERE category = %s", (category,)).fetchone()
        if previous and previous[0] == files.manifest and not force:
            return {"category": category, "skipped": True}
        products = _stage(conn, files.products, "stage_products", PRODUCT_FIELDS, normalize.product, batch_size, category)
        reviews = _stage(conn, files.reviews, "stage_reviews", REVIEW_FIELDS, normalize.review, batch_size)
        orphan = conn.execute(
            "SELECT r.product_id FROM stage_reviews r LEFT JOIN stage_products p USING(product_id) "
            "WHERE p.product_id IS NULL LIMIT 1"
        ).fetchone()
        if orphan:
            raise ValueError(f"{category}: review references missing product {orphan[0]}")
        over = conn.execute(
            "SELECT product_id FROM stage_reviews GROUP BY product_id HAVING count(*) > %s LIMIT 1",
            (files.manifest.get("max_reviews_per_product", 10),)
        ).fetchone()
        if over:
            raise ValueError(f"{category}: review sample cap exceeded for {over[0]}")
        # Snapshot membership is replaced atomically. Other categories remain intact.
        conn.execute("CREATE TEMP TABLE old_products ON COMMIT DROP AS SELECT product_id FROM sg.product_categories WHERE category = %s", (category,))
        conn.execute("CREATE TEMP TABLE old_reviews ON COMMIT DROP AS SELECT product_id, review_id FROM sg.review_categories WHERE category = %s", (category,))
        conn.execute("DELETE FROM sg.review_categories WHERE category = %s", (category,))
        conn.execute("DELETE FROM sg.product_categories WHERE category = %s", (category,))
        _merge(conn, "stage_products", "products", PRODUCT_FIELDS, ("product_id",), ("contextual_text",))
        conn.execute("INSERT INTO sg.product_categories(category, product_id) SELECT %s, product_id FROM stage_products", (category,))
        conn.execute("DELETE FROM sg.product_numeric_attributes a USING stage_products s WHERE a.product_id=s.product_id")
        conn.execute(
            "INSERT INTO sg.product_numeric_attributes(product_id,name,value,unit) "
            "SELECT s.product_id,a.name,a.value,a.unit FROM stage_products s "
            "CROSS JOIN LATERAL jsonb_to_recordset(s.numeric_attributes) AS a(name text,value numeric,unit text)"
        )
        _merge(conn, "stage_reviews", "reviews", REVIEW_FIELDS, ("product_id", "review_id"), ("title", "review_text"))
        conn.execute("INSERT INTO sg.review_categories(category, product_id, review_id) SELECT %s, product_id, review_id FROM stage_reviews", (category,))
        conn.execute("DELETE FROM sg.reviews r USING old_reviews o WHERE r.product_id=o.product_id AND r.review_id=o.review_id AND NOT EXISTS (SELECT 1 FROM sg.review_categories c WHERE c.product_id=r.product_id AND c.review_id=r.review_id)")
        conn.execute("DELETE FROM sg.products p USING old_products o WHERE p.product_id=o.product_id AND NOT EXISTS (SELECT 1 FROM sg.product_categories c WHERE c.product_id=p.product_id)")
        # Keep the display category valid when a product occurs in multiple source categories.
        conn.execute("UPDATE sg.products p SET category = (SELECT min(c.category) FROM sg.product_categories c WHERE c.product_id=p.product_id) WHERE p.product_id IN (SELECT product_id FROM old_products) AND NOT EXISTS (SELECT 1 FROM sg.product_categories c WHERE c.product_id=p.product_id AND c.category=p.category)")
        relationships = 0
        with conn.cursor().copy("COPY sg.relationships (category, source_product_id, target_product_id, relationship_type, target_in_sampled_catalogue) FROM STDIN") as copy:
            for batch in pq.ParquetFile(files.relationships).iter_batches(batch_size=batch_size):
                for row in batch.to_pylist():
                    copy.write_row((category, normalize.identifier(row["source_product_id"]),
                                    normalize.identifier(row["target_product_id"]), row["relationship_type"],
                                    row["target_in_sampled_catalogue"]))
                    relationships += 1
        bad = conn.execute(
            "SELECT 1 FROM sg.relationships r WHERE r.category=%s AND r.target_in_sampled_catalogue <> "
            "EXISTS (SELECT 1 FROM sg.product_categories c WHERE c.category=r.category AND c.product_id=r.target_product_id) LIMIT 1",
            (category,)
        ).fetchone()
        if bad:
            raise ValueError(f"{category}: relationship target flag does not match category")
        conn.execute(
            "INSERT INTO sg.ingestion_runs(category,manifest,product_count,review_count,relationship_count) "
            "VALUES (%s,%s,%s,%s,%s) ON CONFLICT(category) DO UPDATE SET manifest=EXCLUDED.manifest, "
            "product_count=EXCLUDED.product_count,review_count=EXCLUDED.review_count, "
            "relationship_count=EXCLUDED.relationship_count,imported_at=now()",
            (category, Jsonb(files.manifest), products, reviews, relationships)
        )
    return dict(category=category, products=products, reviews=reviews, relationships=relationships)


def import_categories(dsn: str, source_root: Path, categories=None, expected_schema_version="1.0",
                      batch_size=512, force=False):
    source_root = source_root.expanduser().resolve()
    selected = sorted(p.name for p in source_root.iterdir() if p.is_dir() and (p / "COMPLETE.json").is_file()) if categories is None else list(dict.fromkeys(categories))
    if not selected:
        raise ValueError(f"No completed categories under {source_root}")
    results = []
    for category in selected:
        if Path(category).name != category or category in (".", ".."):
            raise ValueError(f"Invalid category: {category}")
        print(f"Importing {category}", flush=True)
        result = import_category(dsn, source_root / category, expected_schema_version, batch_size, force)
        print(result, flush=True)
        results.append(result)
    return results
