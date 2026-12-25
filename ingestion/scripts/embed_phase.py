"""Embed products and reviews sequentially, then build vector indexes."""
import argparse

from workflow import run_cli


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", choices=("cpu", "cuda", "mps"))
    parser.add_argument("--batch-size", type=int)
    parser.add_argument("--skip-indexes", action="store_true")
    args = parser.parse_args()
    if args.batch_size is not None and args.batch_size < 1:
        parser.error("--batch-size must be positive")
    options = []
    if args.device:
        options.extend(["--device", args.device])
    if args.batch_size:
        options.extend(["--batch-size", str(args.batch_size)])
    for kind in ("products", "reviews"):
        print(f"Embedding {kind}", flush=True)
        run_cli(".venv-rag", "embed", "--kind", kind, *options)
    if not args.skip_indexes:
        print("Building vector indexes", flush=True)
        run_cli(".venv", "indexes")
    run_cli(".venv", "status")


if __name__ == "__main__":
    main()
