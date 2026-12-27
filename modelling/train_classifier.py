"""Train and evaluate the study classifier, or classify a saved session."""
import argparse
import json
from pathlib import Path

import joblib

from attack_analysis import load_processed, project_root
from attack_classifier import FEATURES, evaluate, fit_and_save, labelled_dataset, predict_session


def run_study(root, windows=(15, 5)):
    processed = root / "modelling/outputs/processed"
    if not (processed / "quality.json").exists():
        raise FileNotFoundError("Run 01_clean_process.ipynb first")
    tables = load_processed(processed)
    output = root / "modelling/outputs/classifier"
    datasets = root / "modelling/datasets"
    output.mkdir(parents=True, exist_ok=True)
    datasets.mkdir(parents=True, exist_ok=True)
    results = {}
    for window in windows:
        dataset, excluded = labelled_dataset(tables, window)
        dataset.to_csv(datasets / f"session_features_{window}.csv", index=False)
        excluded.to_csv(output / f"excluded_{window}.csv", index=False)
        oof, scores, report, matrix = evaluate(dataset)
        oof.to_csv(output / f"out_of_fold_{window}.csv", index=False)
        (output / f"metrics_{window}.json").write_text(json.dumps({
            "window": window, "sessions": len(dataset), "classes": dataset.attack_type.value_counts().to_dict(),
            "evaluation": "leave one catalogue anchor out", "baseline": "uniform random, fixed seeds",
            "expected_chance_accuracy": 0.25, "scores": scores,
            "classification_report": report, "confusion_matrix": matrix.tolist(),
        }, indent=2) + "\n", encoding="utf-8")
        fit_and_save(dataset, window, root / "modelling/models")
        results[window] = {"dataset": dataset, "excluded": excluded, "oof": oof,
                           "scores": scores, "report": report, "matrix": matrix}
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("train")
    predict = sub.add_parser("predict")
    predict.add_argument("--window", type=int, choices=(5, 15), default=15)
    predict.add_argument("--session-id", required=True)
    args = parser.parse_args()
    root = project_root()
    if args.command == "train":
        for window, result in run_study(root).items():
            print(window, "queries per session", result["scores"])
    else:
        path = root / f"modelling/models/attack_classifier_{args.window}.joblib"
        # Load only models created by this project or another trusted source.
        bundle = joblib.load(path)
        tables = load_processed(root / "modelling/outputs/processed")
        print(json.dumps(predict_session(bundle, tables, args.session_id), indent=2))


if __name__ == "__main__":
    main()
