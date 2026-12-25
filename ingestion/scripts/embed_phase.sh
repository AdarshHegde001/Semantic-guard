#!/bin/bash
set -euo pipefail

cd "$(dirname "$0")/../.."
exec .venv-rag/bin/python ingestion/scripts/embed_phase.py --skip-indexes "$@"
