# Sampling notebooks

This folder contains Google Colab notebooks for inspecting and sampling the
Amazon Reviews 2023 source files. They create the Parquet data lake inputs for
[`ingestion/`](../README.md); they do not load PostgreSQL, build embeddings, or
run the RAG engine.

## Notebooks

- `notebooks/01_dataset_exploration.ipynb` downloads and scans a category's
  metadata file and summarizes schema, malformed or duplicate records,
  missingness, categories, ratings, and size estimates.
- `notebooks/02_category_sampling.ipynb` samples products and associated
  reviews, extracts metadata-provided relationships, and writes Parquet files
  and manifests to Google Drive.

## Run in Colab

Open `02_category_sampling.ipynb` in Colab, mount Google Drive when prompted,
and run the notebook cells. The notebook processes the category list in its
configuration. The project database is configured for four pilot categories:
`Beauty_and_Personal_Care` (20,000 products), `Electronics` (25,000),
`Home_and_Kitchen` (25,000), and `Cell_Phones_and_Accessories` (15,000).
Sampling other categories may create data files, but they are not imported by
the default four-category ingestion command.

For each category, the notebook downloads metadata and review gzip files,
samples products with a seeded stratified reservoir, and samples reviews linked
by `parent_asin` with rating-band quotas and temporal spread. It handles one
category at a time and publishes a staged folder only after the Parquet outputs
pass its checks. Completed categories are skipped on rerun; incomplete output
folders stop for inspection rather than being silently overwritten.

Outputs are stored in Google Drive under
`MyDrive/Semantic-guard-data/v1/<CATEGORY>/`. Each category contains
`products.parquet`, `reviews.parquet`, `relationships.parquet`, and completion
metadata. The notebook also writes sampling configuration and dataset
manifests under `manifests/<CATEGORY>/`. Copy completed category folders to the
repository's `data/v1/` before running ingestion. Local data is excluded from
Git.

The notebooks query the dataset's published category download links. Keep the
source attribution and dataset terms with any use or redistribution of the
resulting data. Sampling runs and resulting files are managed in Colab/Drive;
running a notebook in this repository does not create those remote outputs
automatically.
