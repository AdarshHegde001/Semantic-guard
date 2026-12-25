-- Semantic Guard owns only this namespace. Existing public tables are untouched.
CREATE SCHEMA IF NOT EXISTS sg;
CREATE TABLE IF NOT EXISTS sg.schema_migrations (
    version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS sg.products (
    product_id text PRIMARY KEY,
    title text, brand text, category text NOT NULL,
    category_path jsonb NOT NULL DEFAULT '[]',
    description text, features jsonb NOT NULL DEFAULT '[]',
    price numeric(18,4) CHECK (price >= 0), currency text,
    average_rating double precision CHECK (average_rating BETWEEN 0 AND 5),
    rating_count bigint CHECK (rating_count >= 0), availability text,
    specifications jsonb NOT NULL DEFAULT '{}', numeric_attributes jsonb NOT NULL DEFAULT '[]',
    identifiers text[] NOT NULL DEFAULT '{}',
    contextual_text text NOT NULL, source_record jsonb NOT NULL,
    embedding vector(768), embedding_model text,
    review_summary text, is_honeypot boolean NOT NULL DEFAULT false,
    search_vector tsvector GENERATED ALWAYS AS
        (to_tsvector('english'::regconfig, coalesce(contextual_text, ''))) STORED,
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS sg.product_categories (
    category text NOT NULL, product_id text NOT NULL REFERENCES sg.products ON DELETE CASCADE,
    PRIMARY KEY (category, product_id)
);
CREATE INDEX IF NOT EXISTS product_categories_product_idx ON sg.product_categories(product_id);
CREATE INDEX IF NOT EXISTS products_filters_idx ON sg.products(category, brand, price, average_rating);
CREATE INDEX IF NOT EXISTS products_search_idx ON sg.products USING gin(search_vector);
CREATE INDEX IF NOT EXISTS products_identifiers_idx ON sg.products USING gin(identifiers);
CREATE TABLE IF NOT EXISTS sg.product_numeric_attributes (
    product_id text NOT NULL REFERENCES sg.products ON DELETE CASCADE,
    name text NOT NULL, value numeric NOT NULL, unit text NOT NULL,
    PRIMARY KEY (product_id, name)
);
CREATE INDEX IF NOT EXISTS product_numeric_lookup_idx
    ON sg.product_numeric_attributes(name, unit, value);
CREATE TABLE IF NOT EXISTS sg.reviews (
    product_id text NOT NULL REFERENCES sg.products ON DELETE CASCADE,
    review_id text NOT NULL, title text, review_text text NOT NULL,
    rating double precision CHECK (rating BETWEEN 1 AND 5),
    verified_purchase boolean, created_at timestamptz,
    helpful_vote bigint, source_record jsonb NOT NULL,
    embedding vector(768), embedding_model text,
    PRIMARY KEY (product_id, review_id)
);
CREATE TABLE IF NOT EXISTS sg.review_categories (
    category text NOT NULL, product_id text NOT NULL, review_id text NOT NULL,
    PRIMARY KEY (category, product_id, review_id),
    FOREIGN KEY (product_id, review_id) REFERENCES sg.reviews ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS review_categories_review_idx ON sg.review_categories(product_id, review_id);
CREATE TABLE IF NOT EXISTS sg.relationships (
    category text NOT NULL, source_product_id text NOT NULL,
    target_product_id text NOT NULL, relationship_type text NOT NULL,
    target_in_sampled_catalogue boolean NOT NULL,
    PRIMARY KEY (category, source_product_id, target_product_id, relationship_type),
    FOREIGN KEY (category, source_product_id) REFERENCES sg.product_categories(category, product_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS sg.ingestion_runs (
    category text PRIMARY KEY, manifest jsonb NOT NULL,
    product_count bigint NOT NULL, review_count bigint NOT NULL,
    relationship_count bigint NOT NULL, imported_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS sg.query_telemetry (
    event_id uuid PRIMARY KEY, session_id text, timestamp timestamptz NOT NULL DEFAULT now(),
    raw_query text NOT NULL, query_embedding vector(768), extracted_intent text,
    extracted_filters jsonb NOT NULL DEFAULT '{}',
    retrieved_product_ids text[] NOT NULL DEFAULT '{}',
    final_ranked_product_ids text[] NOT NULL DEFAULT '{}',
    retrieved_review_ids text[] NOT NULL DEFAULT '{}',
    retrieval_metadata jsonb NOT NULL DEFAULT '{}', hit_honeypot boolean NOT NULL DEFAULT false
);
CREATE INDEX IF NOT EXISTS telemetry_session_time_idx ON sg.query_telemetry(session_id, timestamp);
CREATE INDEX IF NOT EXISTS telemetry_time_idx ON sg.query_telemetry(timestamp);
