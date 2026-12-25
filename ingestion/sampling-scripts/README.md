# Amazon Reviews 2023 acquisition notebooks

These Google Colab notebooks implement the acquisition and Google Drive data lake stage only. They do not create chunks, embeddings, vector indexes, databases, or RAG endpoints.

## Notebooks

- `notebooks/01_dataset_exploration.ipynb` downloads the initial category's official metadata `.jsonl.gz`, scans it incrementally, and reports schema examples, valid/malformed/duplicate counts, missingness, subcategory and rating distributions, descriptions/features/details, and compressed/uncompressed size estimates.
- `notebooks/02_category_sampling.ipynb` downloads each configured category's metadata and review `.jsonl.gz` files, samples products with a seeded proportional stratified reservoir by metadata subcategory, selects associated reviews through `parent_asin`, samples rating bands, extracts metadata-provided relationships, and writes three separate Parquet files plus manifests to Drive.

## First run

Open `02_category_sampling.ipynb` in Colab and run all cells. It processes all 34 categories listed by the official dataset, in sequence. The project targets are 20,000 for `Beauty_and_Personal_Care`, 25,000 for `Electronics` and `Home_and_Kitchen`, and 15,000 for the other three specified categories. Categories without a specified target use the default of 15,000. The notebook prints progress and publishes each category folder before moving to the next.

The notebooks read the official dataset page and follow its category-specific download links for the compressed metadata and review files. This avoids relying on a separately constructed host URL.

They save compressed source downloads to temporary `/content` storage, process categories one at a time, remove each category source after successful publication, and save outputs to `MyDrive/Semantic-guard-data/v1/<CATEGORY>/`. Each category is saved to its own folder under `v1/`. A completed category is skipped on rerun, so the notebook can resume after an interruption without overwriting it. An existing incomplete folder stops the run for inspection. The three Parquet files are written into a staging directory, checked for row count and schema, then the directory is renamed into place. The Parquet outputs carry explicit stable schemas, including list types for category paths, descriptions, and features; `source_record_json` retains the original record fields, including fields not promoted into top-level columns.

## Outputs

For each category, the notebook produces `products.parquet`, `reviews.parquet`, and `relationships.parquet`. Per-category `dataset_manifest.json` and `sampling_config.json` are stored under `manifests/<CATEGORY>/`. Parquet compression is Zstandard. Related products absent from the sampled product catalogue are retained and marked with `target_in_sampled_catalogue = false`.

The review sample uses the configured 3 low (1–2 star), 2 middle (3 star), and 5 high (4–5 star) review quotas per product where enough reviews exist. Products with no matching reviews remain in `products.parquet`. Review candidates are bounded to twice each rating-band quota per product before choosing a time-spread subset. The products are stratified using the second level of the source `categories` hierarchy where available, with `Unknown` as a stratum for missing hierarchies.

The inventory and full sampling process have not been run from this workspace; execute them in Colab to create Drive outputs.
