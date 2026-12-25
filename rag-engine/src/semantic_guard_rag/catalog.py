import re
from decimal import Decimal

import psycopg
from psycopg.rows import dict_row

from .models import vector_literal
from .schemas import Bounds, QueryPlan


class ClarificationRequired(ValueError):
    pass


def normalized_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")


# Units match the ingestion normalizer. Convert only known quantities.
UNITS = {
    "g": ("g", "1"), "kg": ("g", "1000"), "oz": ("g", "28.349523125"),
    "lb": ("g", "453.59237"), "lbs": ("g", "453.59237"),
    "mm": ("mm", "1"), "cm": ("mm", "10"), "m": ("mm", "1000"),
    "inch": ("mm", "25.4"), "inches": ("mm", "25.4"), "in": ("mm", "25.4"),
    "gb": ("GB", "1"), "tb": ("GB", "1000"), "mb": ("GB", "0.001"),
    "mah": ("mAh", "1"), "w": ("W", "1"), "watts": ("W", "1"),
    "hz": ("Hz", "1"), "khz": ("Hz", "1000"), "mhz": ("Hz", "1000000"),
    "ghz": ("Hz", "1000000000"), "number": ("number", "1"),
}

PRODUCT_COLUMNS = """p.product_id, p.title, p.brand, p.category, p.category_path,
    p.price, p.currency, p.average_rating, p.rating_count, p.availability,
    p.specifications, p.description, p.features, p.contextual_text"""
SORTS = {
    "price_asc": "p.price ASC NULLS LAST",
    "price_desc": "p.price DESC NULLS LAST",
    "rating_desc": "p.average_rating DESC NULLS LAST",
    "rating_asc": "p.average_rating ASC NULLS LAST",
    "rating_count_desc": "p.rating_count DESC NULLS LAST",
    "relevance": "p.average_rating DESC NULLS LAST",
}


def add_bounds(clauses: list, params: list, column: str, bounds: Bounds):
    for value, operator in (
        (bounds.minimum, ">=" if bounds.minimum_inclusive else ">"),
        (bounds.maximum, "<=" if bounds.maximum_inclusive else "<"),
    ):
        if value is not None:
            clauses.append(f"{column} {operator} %s")
            params.append(value)


class Catalog:
    def __init__(self, connection: psycopg.Connection, aliases: dict | None = None):
        self.conn = connection
        self.aliases = aliases or {}
        self.attribute_names: dict[tuple[str, str], list[str]] = {}

    def rows(self, sql: str, params=()) -> list[dict]:
        with self.conn.cursor(row_factory=dict_row) as cursor:
            cursor.execute(sql, params)
            return cursor.fetchall()

    def resolve_product(self, name: str) -> str:
        rows = self.rows(
            """SELECT product_id FROM sg.products
               WHERE product_id = upper(%s) OR identifiers @> ARRAY[upper(%s)]::text[]
                  OR lower(title) = lower(%s) LIMIT 3""", (name, name, name))
        if len(rows) != 1:
            raise ClarificationRequired(f"Product '{name}' could not be uniquely resolved. Supply its ASIN.")
        return rows[0]["product_id"]

    def resolve(self, plan: QueryPlan) -> list[str]:
        filters = plan.filters
        if filters.brand:
            found = self.rows("SELECT DISTINCT brand FROM sg.products WHERE lower(brand)=lower(%s)",
                              (filters.brand,))
            if not found:
                raise ClarificationRequired(f"Brand '{filters.brand}' was not found.")
        if filters.category:
            found = self.rows("""
                SELECT 1 FROM sg.product_categories
                WHERE lower(replace(category, '_', ' ')) = lower(replace(%s, '_', ' '))
                UNION ALL
                SELECT 1 FROM sg.products p
                WHERE jsonb_typeof(p.category_path) = 'array' AND EXISTS (
                  SELECT 1 FROM jsonb_array_elements_text(p.category_path) AS path(value)
                  WHERE lower(replace(path.value, '_', ' ')) = lower(replace(%s, '_', ' '))
                ) LIMIT 1""", (filters.category, filters.category))
            if not found:
                raise ClarificationRequired(f"Category '{filters.category}' was not found in the catalogue.")
        for attr in filters.numeric_attributes:
            name = normalized_name(attr.name)
            unit = UNITS.get(attr.unit.lower().strip())
            names = list(dict.fromkeys([name] + self.aliases.get(name, [])))
            rows = self.rows("SELECT DISTINCT name, unit FROM sg.product_numeric_attributes WHERE name=ANY(%s)", (names,))
            matches = [row["name"] for row in rows if unit and row["unit"] == unit[0]]
            if not unit or not matches:
                raise ClarificationRequired(f"Specification '{attr.name}' in '{attr.unit}' could not be resolved.")
            self.attribute_names[(name, unit[0])] = sorted(set(matches))
            attr.name, attr.unit = name, unit[0]
            scale = Decimal(unit[1])
            for field in ("minimum", "maximum"):
                value = getattr(attr.bounds, field)
                if value is not None:
                    setattr(attr.bounds, field, value * scale)
        names = list(dict.fromkeys(plan.product_identifiers + plan.comparison_products))
        return list(dict.fromkeys(self.resolve_product(name) for name in names))

    def constraints(self, plan: QueryPlan, product_ids: list[str]) -> tuple[str, list]:
        clauses, params = ["TRUE"], []
        f = plan.filters
        if product_ids:
            clauses.append("p.product_id = ANY(%s)")
            params.append(product_ids)
        if f.brand:
            clauses.append("lower(p.brand) = lower(%s)")
            params.append(f.brand)
        if f.category:
            clauses.append("""(EXISTS (SELECT 1 FROM sg.product_categories c
                WHERE c.product_id=p.product_id AND lower(replace(c.category,'_',' '))=lower(replace(%s,'_',' ')))
                OR EXISTS (SELECT 1 FROM jsonb_array_elements_text(p.category_path) AS path(value)
                WHERE lower(replace(path.value,'_',' '))=lower(replace(%s,'_',' '))))""")
            params.extend([f.category, f.category])
        if f.price:
            add_bounds(clauses, params, "p.price", f.price)
            if f.price.currency:
                clauses.append("upper(p.currency) = %s")
                params.append(f.price.currency)
        if f.rating:
            add_bounds(clauses, params, "p.average_rating", f.rating)
        if f.availability:
            clauses.append("lower(p.availability) = lower(%s)")
            params.append(f.availability)
        for attr in f.numeric_attributes:
            names = self.attribute_names.get((attr.name, attr.unit), [attr.name])
            inner, values = ["a.product_id=p.product_id", "a.name=ANY(%s)", "a.unit=%s"], [names, attr.unit]
            add_bounds(inner, values, "a.value", attr.bounds)
            clauses.append("EXISTS (SELECT 1 FROM sg.product_numeric_attributes a WHERE " + " AND ".join(inner) + ")")
            params.extend(values)
        return " AND ".join(clauses), params

    def list_products(self, plan: QueryPlan, ids: list[str], limit: int) -> list[dict]:
        where, params = self.constraints(plan, ids)
        order = SORTS[plan.sort]
        return self.rows(f"SELECT {PRODUCT_COLUMNS} FROM sg.products p WHERE {where} "
                         f"ORDER BY {order}, p.product_id LIMIT %s", (*params, limit))

    def count(self, plan: QueryPlan, ids: list[str]) -> int:
        where, params = self.constraints(plan, ids)
        return self.rows(f"SELECT count(*) AS count FROM sg.products p WHERE {where}", params)[0]["count"]

    def has_embeddings(self, identity: str) -> bool:
        return bool(self.rows("SELECT 1 FROM sg.products WHERE embedding IS NOT NULL AND embedding_model=%s LIMIT 1",
                              (identity,)))

    def lexical(self, query: str, plan: QueryPlan, ids: list[str], limit: int) -> list[dict]:
        where, params = self.constraints(plan, ids)
        return self.rows(f"""WITH q AS (SELECT websearch_to_tsquery('english', %s) AS terms)
            SELECT {PRODUCT_COLUMNS}, ts_rank_cd(p.search_vector, q.terms) AS lexical_score
            FROM sg.products p CROSS JOIN q WHERE {where} AND p.search_vector @@ q.terms
            ORDER BY lexical_score DESC, p.product_id LIMIT %s""", (query, *params, limit))

    def dense(self, vector: list[float], identity: str, plan: QueryPlan,
              ids: list[str], limit: int, exact_fallback: bool = True) -> list[dict]:
        where, params = self.constraints(plan, ids)
        literal = vector_literal(vector)
        rows = self.rows(f"""SELECT {PRODUCT_COLUMNS}, p.embedding <=> %s::vector AS distance
            FROM sg.products p WHERE {where} AND p.embedding IS NOT NULL AND p.embedding_model=%s
            ORDER BY distance LIMIT %s""", (literal, *params, identity, limit))
        if exact_fallback and len(rows) < limit:
            # Materialize eligible rows so a selective filter cannot underfill the
            # result merely because the approximate index missed candidates.
            rows = self.rows(f"""WITH eligible AS MATERIALIZED (
                SELECT p.product_id, p.embedding FROM sg.products p
                WHERE {where} AND p.embedding IS NOT NULL AND p.embedding_model=%s
            ) SELECT {PRODUCT_COLUMNS}, e.embedding <=> %s::vector AS distance
              FROM eligible e JOIN sg.products p ON p.product_id=e.product_id
              ORDER BY distance, p.product_id LIMIT %s""", (*params, identity, literal, limit))
        return sorted(rows, key=lambda row: (row["distance"], row["product_id"]))

    def reviews(self, ids: list[str], vector: list[float], identity: str,
                per_product: int, candidates: int, perspective: str = "any") -> list[dict]:
        if not ids:
            return []
        rating_filter = {"positive": "AND rating >= 4", "critical": "AND rating <= 2"}.get(perspective, "")
        rows = self.rows(f"""WITH scored AS (
            SELECT product_id, review_id, title, review_text, rating, verified_purchase,
              embedding <=> %s::vector AS distance
            FROM sg.reviews WHERE product_id = ANY(%s) AND embedding IS NOT NULL
              AND embedding_model=%s {rating_filter}
            ), ranked AS (
              SELECT *, row_number() OVER (PARTITION BY product_id ORDER BY distance, review_id) AS rank
              FROM scored
            ) SELECT * FROM ranked WHERE rank <= %s ORDER BY product_id, distance, review_id""",
            (vector_literal(vector), ids, identity, candidates))
        # Prefer a mix of critical and positive perspectives when both are relevant.
        result = []
        for pid in ids:
            matches = [r for r in rows if r["product_id"] == pid]
            chosen = []
            predicates = (lambda r: r["rating"] is not None and r["rating"] <= 2,
                          lambda r: r["rating"] is not None and r["rating"] >= 4) if perspective == "balanced" else ()
            for predicate in predicates:
                match = next((r for r in matches if predicate(r)), None)
                if match and len(chosen) < per_product:
                    chosen.append(match)
            chosen.extend(r for r in matches if r not in chosen)
            result.extend(chosen[:per_product])
        return result
