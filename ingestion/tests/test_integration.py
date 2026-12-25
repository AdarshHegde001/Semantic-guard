"""Opt-in isolated PostgreSQL cluster. Never connects to the user's database."""
import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path

import psycopg
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from semantic_guard_ingestion.loader import import_category, ensure_schema


@pytest.fixture
def database():
    binary = os.environ.get("SG_TEST_PG_BIN")
    if not binary:
        pytest.skip("Set SG_TEST_PG_BIN to a PostgreSQL bin directory with pgvector installed")
    with tempfile.TemporaryDirectory(prefix="sg-test-", dir="/tmp") as tmp:
        root = Path(tmp)
        data = root / "data"
        def run(*args):
            subprocess.run([str(Path(binary) / args[0]), *map(str, args[1:])],
                           check=True, stdout=subprocess.DEVNULL)
        run("initdb", "-D", data, "-A", "trust", "-U", "sgtest")
        run("pg_ctl", "-D", data, "-l", root / "log", "-o",
            f"-c listen_addresses='' -c unix_socket_directories='{root}'", "-w", "start")
        try:
            dsn = f"host={root} dbname=postgres user=sgtest"
            with psycopg.connect(dsn) as conn:
                conn.execute("CREATE EXTENSION vector")
            yield dsn
        finally:
            run("pg_ctl", "-D", data, "-m", "fast", "-w", "stop")


def make_category(root, name="Electronics"):
    directory = root / name
    directory.mkdir()
    products = [{"product_id": "B001", "parent_asin": "B001", "asin": None,
                 "title": "Monitor", "main_category": None, "categories": [],
                 "description": ["Display"], "features": ["HDMI"], "brand": "Acme",
                 "price": "99.95", "average_rating": 4.5, "rating_count": 12,
                 "details_json": '{"Weight":"2 pounds"}', "images_json": None,
                 "videos_json": None, "source_record_json": '{"categories":["Electronics","Monitors"]}'}]
    reviews = [{"review_id": "r1", "asin": "B001", "parent_asin": "B001", "rating": 4.0,
                "title": "Good", "text": "Works well", "timestamp": 0,
                "verified_purchase": True, "helpful_vote": 0, "source_record_json": "{}"}]
    pq.write_table(pa.Table.from_pylist(products), directory / "products.parquet")
    pq.write_table(pa.Table.from_pylist(reviews), directory / "reviews.parquet")
    schema = pa.schema([(name, pa.string()) for name in
                        ("source_product_id", "target_product_id", "relationship_type", "source_category")]
                       + [("target_in_sampled_catalogue", pa.bool_())])
    pq.write_table(pa.Table.from_pylist([], schema=schema), directory / "relationships.parquet")
    files = {}
    for file in directory.glob("*.parquet"):
        files[file.name] = dict(rows=pq.ParquetFile(file).metadata.num_rows,
                                bytes=file.stat().st_size,
                                sha256=hashlib.sha256(file.read_bytes()).hexdigest())
    manifest = dict(category=name, completed=True, schema_version="1.0", files=files,
                    actual_products_sampled=1, actual_reviews_sampled=1, actual_relationships_extracted=0)
    (directory / "dataset_manifest.json").write_text(json.dumps(manifest))
    (directory / "COMPLETE.json").write_text('{"completed":true}')
    return directory


def test_import_resume_and_shared_membership(database, tmp_path):
    directory = make_category(tmp_path)
    assert import_category(database, directory)["products"] == 1
    assert import_category(database, directory)["skipped"]
    with psycopg.connect(database) as conn:
        conn.execute("UPDATE sg.products SET embedding = %s::vector, embedding_model='test'",
                     ("[" + ",".join(["0"] * 768) + "]",))
    import_category(database, directory, force=True)
    second = make_category(tmp_path, "Home_and_Kitchen")
    import_category(database, second)
    with psycopg.connect(database) as conn:
        assert conn.execute("SELECT count(*) FROM sg.products").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM sg.product_categories").fetchone()[0] == 2
        assert conn.execute("SELECT embedding_model FROM sg.products").fetchone()[0] == "test"
        assert conn.execute("SELECT count(*) FROM sg.reviews").fetchone()[0] == 1
