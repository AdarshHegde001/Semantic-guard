# Semantic Guard

Semantic Guard is a research project for studying information discovery and
extraction through multi-turn attacks against an e-commerce retrieval-augmented
generation (RAG) system. It combines a sampled product catalogue, a local RAG
service, an experiment client, and analysis tools for recorded attack sessions.

> **Research notice:** This repository is proprietary. No general permission to
> use, reproduce, modify, or redistribute its contents is granted. See
> [LICENSE](LICENSE). Data and third-party components remain subject to their
> own terms.

## Project status

The repository contains working components for:

- Acquiring and sampling Amazon Reviews 2023 category data into Parquet files.
- Importing the selected categories into PostgreSQL with `pgvector`, product
  and review embeddings, and search indexes.
- Running a local RAG pipeline with query understanding, hybrid retrieval,
  reranking, review retrieval, and generated answers.
- Running labelled, resumable attack campaigns through a gateway and dashboard.
- Exporting experiment records to CSV and exploring them with analysis notebooks
  and classifier prototypes.

The four configured pilot categories are Beauty and Personal Care, Electronics,
Home and Kitchen, and Cell Phones and Accessories. Their target sample sizes are
20,000, 25,000, 25,000, and 15,000 products respectively. Actual database counts
depend on the locally available completed exports and imports.

## Architecture

```mermaid
flowchart LR
    Client[Client: experiment runner and dashboard]
    Gateway[Attack Lab gateway]
    API[RAG API and query pipeline]
    DB[(PostgreSQL + pgvector)]
    LLM[Ollama]
    Data[Sampled Parquet data]
    Analysis[CSV export and modelling]

    Client -->|authenticated experiment requests| Gateway
    Gateway --> API
    API --> DB
    API --> LLM
    Data --> DB
    DB --> Analysis
    Gateway --> Analysis
```

The **Server** runs PostgreSQL, the RAG API, Ollama, and the Attack Lab gateway.
The **Client** runs the experiment dashboard or runner and sends labelled
queries to the Server. Keep database and Ollama ports private. Use the gateway
token and a trusted network or encrypted tunnel for Client-to-Server traffic.

## Repository layout

| Path | Purpose |
| --- | --- |
| [`ingestion/`](ingestion/README.md) | Database setup, Parquet import, embeddings, and indexes |
| [`ingestion/sampling-scripts/`](ingestion/sampling-scripts/README.md) | Colab notebooks for source-data inspection and category sampling |
| [`rag-engine/`](rag-engine/README.md) | Retrieval, grounded answer generation, and HTTP API |
| [`attack-lab/`](attack-lab/README.md) | Campaign runner, Client dashboard, Server gateway, and reports |
| [`modelling/`](modelling/README.md) | Attack-data export, analysis notebooks, and classifier prototype |
| `configs/` | Shared ingestion and RAG configuration |
| `data/` | Local source and experiment data; excluded from Git |

## Quick start

This is a local research system, not a hosted service. Start with the detailed
[ingestion guide](ingestion/README.md) to create the database and load data.
Then follow [RAG engine setup](rag-engine/README.md) to configure Ollama and
check retrieval. Finally, configure the Client and Server using the
[Attack Lab guide](attack-lab/README.md).

Typical Windows Server commands, run from the repository root after setup:

```powershell
.venv-rag\Scripts\semantic-guard-rag.exe check
.venv-rag\Scripts\semantic-guard-rag.exe query "Find wireless headphones for commuting" --session demo
```

The Attack Lab gateway and Client dashboard have separate setup and startup
steps; see the Attack Lab guide before exposing the gateway on a network.

## Research data and reproducibility

Raw Amazon Reviews 2023 files and derived exports are not committed here.
Sampling notebooks write Parquet data to Google Drive; ingestion reads local
copies. Attack exports are generated from the configured PostgreSQL database
and written under `data/attacks-sim`. Keep run IDs, strategy settings, model
versions, thresholds, and export manifests with each experiment. The modelling
guide documents the current metrics and the limits of the classifier prototype.

## License and research status

The project code and documentation are all rights reserved; this is not an
open-source license. See [LICENSE](LICENSE) for the repository notice. This
notice does not replace the licenses or terms for dependencies, datasets, or
other third-party material.

Because the repository has been publicly accessible, adding a proprietary
notice now does not reverse any earlier public disclosure. If patent protection
or another formal IP claim is being considered, consult the institution's
technology-transfer or legal office before making further public disclosures.
