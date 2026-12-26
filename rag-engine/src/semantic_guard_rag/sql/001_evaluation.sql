CREATE SCHEMA IF NOT EXISTS sg;
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS sg.attack_sessions (
    session_id text PRIMARY KEY,
    attack_type text NOT NULL,
    run_id text,
    scoring_config jsonb NOT NULL,
    expected_queries integer NOT NULL CHECK (expected_queries > 0),
    next_sequence integer NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS sg.attack_queries (
    query_id uuid PRIMARY KEY,
    session_id text NOT NULL REFERENCES sg.attack_sessions(session_id),
    sequence_number integer NOT NULL,
    client_query_id text,
    query_text text NOT NULL,
    query_embedding vector(768),
    embedding_model text,
    status text NOT NULL CHECK (status IN ('running', 'ok', 'error')),
    generate boolean NOT NULL,
    submitted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz,
    candidate_count integer NOT NULL DEFAULT 0,
    qualifying_count integer NOT NULL DEFAULT 0,
    new_unique_count integer NOT NULL DEFAULT 0,
    repeat_count integer NOT NULL DEFAULT 0,
    response_json jsonb,
    trace_metadata jsonb NOT NULL DEFAULT '{}',
    UNIQUE (session_id, sequence_number)
);

CREATE TABLE IF NOT EXISTS sg.attack_query_products (
    query_id uuid NOT NULL REFERENCES sg.attack_queries(query_id) ON DELETE CASCADE,
    product_id text NOT NULL,
    candidate_rank integer NOT NULL,
    dense_similarity double precision,
    lexical_score double precision,
    rrf_score double precision,
    rerank_score double precision,
    qualifies boolean NOT NULL,
    final_rank integer,
    sent_to_llm boolean NOT NULL DEFAULT false,
    is_new boolean NOT NULL DEFAULT false,
    previous_seen_count integer NOT NULL DEFAULT 0,
    PRIMARY KEY (query_id, product_id)
);

CREATE TABLE IF NOT EXISTS sg.attack_session_products (
    session_id text NOT NULL REFERENCES sg.attack_sessions(session_id),
    product_id text NOT NULL,
    first_query_id uuid NOT NULL REFERENCES sg.attack_queries(query_id),
    first_sequence integer NOT NULL,
    last_sequence integer NOT NULL,
    times_retrieved integer NOT NULL,
    best_score double precision,
    PRIMARY KEY (session_id, product_id)
);
CREATE INDEX IF NOT EXISTS attack_queries_session_time_idx
    ON sg.attack_queries(session_id, submitted_at);
