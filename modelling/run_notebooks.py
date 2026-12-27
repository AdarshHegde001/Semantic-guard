"""Execute the study notebooks using the Python environment running this script."""
import json
import argparse
import sys
import tempfile
from pathlib import Path

import nbformat
from jupyter_client import KernelManager
from jupyter_client.kernelspec import KernelSpecManager
from nbclient import NotebookClient

ROOT = Path(__file__).resolve().parents[1]
NOTEBOOKS = ("01_clean_process.ipynb", "02_analyse_visualise.ipynb",
             "03_classify_attacks.ipynb", "04_classifier_evaluation.ipynb")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--notebook", choices=NOTEBOOKS, help="Execute only this notebook")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="semantic-study-kernel-") as temp:
        spec_dir = Path(temp) / "semantic-study"
        spec_dir.mkdir()
        (spec_dir / "kernel.json").write_text(json.dumps({
            "argv": [sys.executable, "-m", "ipykernel_launcher", "-f", "{connection_file}"],
            "display_name": "Semantic Guard study", "language": "python"
        }), encoding="utf-8")
        specs = KernelSpecManager(kernel_dirs=[temp])
        for name in ((args.notebook,) if args.notebook else NOTEBOOKS):
            path = ROOT / "modelling" / name
            doc = nbformat.read(path, as_version=4)
            manager = KernelManager(kernel_name="semantic-study", kernel_spec_manager=specs)
            try:
                NotebookClient(doc, km=manager, timeout=180,
                               resources={"metadata": {"path": str(ROOT)}}).execute()
            finally:
                if manager.has_kernel:
                    manager.shutdown_kernel(now=True)
            nbformat.write(doc, path)
            print("Executed", name, flush=True)


if __name__ == "__main__":
    main()
