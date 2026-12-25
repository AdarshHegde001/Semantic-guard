-- Run after embedding, when the machine has sufficient free memory and disk.
CREATE INDEX IF NOT EXISTS products_embedding_hnsw_idx
    ON sg.products USING hnsw (embedding vector_cosine_ops) WHERE embedding IS NOT NULL;
CREATE INDEX IF NOT EXISTS reviews_embedding_hnsw_idx
    ON sg.reviews USING hnsw (embedding vector_cosine_ops) WHERE embedding IS NOT NULL;
