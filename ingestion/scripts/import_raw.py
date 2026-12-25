"""Import the configured categories. Pass --all for every completed category."""
import argparse

from workflow import run_cli

if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--source-root")
    parser.add_argument("--config")
    options, import_options = parser.parse_known_args()
    global_options = []
    if options.source_root:
        global_options.extend(["--source-root", options.source_root])
    if options.config:
        global_options.extend(["--config", options.config])
    run_cli(".venv", *global_options, "import", *import_options)
