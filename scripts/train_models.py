from __future__ import annotations

import json
import platform
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
import sklearn
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics import (
    accuracy_score,
    confusion_matrix,
    f1_score,
    hamming_loss,
    precision_recall_fscore_support,
    roc_auc_score,
)
from sklearn.multiclass import OneVsRestClassifier
from sklearn.naive_bayes import ComplementNB
from sklearn.preprocessing import MultiLabelBinarizer
from sklearn.linear_model import LogisticRegression


DATA_DIR = Path("data/processed")
QUALITY_REPORT = DATA_DIR / "data_quality_report.json"
MODEL_PATH = Path("models/website_classifier.joblib")
REPORT_PATH = Path("reports/model_evaluation.json")


def load_split(path: Path, binarizer: MultiLabelBinarizer) -> tuple[list[str], np.ndarray]:
    frame = pd.read_csv(path)
    if not {"text", "labels"}.issubset(frame.columns):
        raise ValueError(f"{path} must contain text and labels columns")
    texts = frame["text"].fillna("").astype(str).tolist()
    labels = [json.loads(value) for value in frame["labels"]]
    return texts, binarizer.transform(labels)


def tune_thresholds(
    truth: np.ndarray,
    probabilities: np.ndarray,
    candidates: np.ndarray | None = None,
) -> np.ndarray:
    if truth.shape != probabilities.shape or truth.ndim != 2:
        raise ValueError("Truth and probability matrices must have the same two-dimensional shape")

    thresholds = candidates if candidates is not None else np.linspace(0.05, 0.95, 19)
    selected = np.full(truth.shape[1], 0.5, dtype=float)
    for column in range(truth.shape[1]):
        best_score = -1.0
        best_distance = float("inf")
        for threshold in thresholds:
            predictions = probabilities[:, column] >= threshold
            score = f1_score(truth[:, column], predictions, zero_division=0)
            distance = abs(float(threshold) - 0.5)
            if score > best_score or (score == best_score and distance < best_distance):
                selected[column] = threshold
                best_score = score
                best_distance = distance
    return selected


def evaluate(
    truth: np.ndarray,
    probabilities: np.ndarray,
    thresholds: np.ndarray,
    labels: list[str],
) -> dict[str, Any]:
    predictions = probabilities >= thresholds
    macro_precision, macro_recall, macro_f1, _ = precision_recall_fscore_support(
        truth, predictions, average="macro", zero_division=0
    )
    micro_precision, micro_recall, micro_f1, _ = precision_recall_fscore_support(
        truth, predictions, average="micro", zero_division=0
    )
    weighted_precision, weighted_recall, weighted_f1, _ = precision_recall_fscore_support(
        truth, predictions, average="weighted", zero_division=0
    )

    per_label: dict[str, Any] = {}
    label_auc_scores: list[float] = []
    for index, label in enumerate(labels):
        true_negative, false_positive, false_negative, true_positive = confusion_matrix(
            truth[:, index], predictions[:, index], labels=[0, 1]
        ).ravel()
        precision, recall, f1, _ = precision_recall_fscore_support(
            truth[:, index],
            predictions[:, index],
            average="binary",
            zero_division=0,
        )
        label_auc = (
            float(roc_auc_score(truth[:, index], probabilities[:, index]))
            if np.unique(truth[:, index]).size == 2
            else None
        )
        if label_auc is not None:
            label_auc_scores.append(label_auc)
        per_label[label] = {
            "precision": float(precision),
            "recall": float(recall),
            "f1": float(f1),
            "roc_auc": label_auc,
            "support": int(truth[:, index].sum()),
            "confusion_matrix": {
                "tn": int(true_negative),
                "fp": int(false_positive),
                "fn": int(false_negative),
                "tp": int(true_positive),
            },
        }

    return {
        "macro_precision": float(macro_precision),
        "macro_recall": float(macro_recall),
        "macro_f1": float(macro_f1),
        "micro_precision": float(micro_precision),
        "micro_recall": float(micro_recall),
        "micro_f1": float(micro_f1),
        "weighted_precision": float(weighted_precision),
        "weighted_recall": float(weighted_recall),
        "weighted_f1": float(weighted_f1),
        "macro_roc_auc": (
            float(np.mean(label_auc_scores)) if label_auc_scores else None
        ),
        "micro_roc_auc": (
            float(roc_auc_score(truth.ravel(), probabilities.ravel()))
            if np.unique(truth).size == 2
            else None
        ),
        "subset_accuracy": float(accuracy_score(truth, predictions)),
        "hamming_loss": float(hamming_loss(truth, predictions)),
        "per_label": per_label,
    }


def top_feature_weights(
    classifier: OneVsRestClassifier,
    vectorizer: TfidfVectorizer,
    labels: list[str],
    limit: int = 12,
) -> dict[str, Any]:
    feature_names = vectorizer.get_feature_names_out()
    explanations: dict[str, Any] = {}
    for label, estimator in zip(labels, classifier.estimators_, strict=True):
        if hasattr(estimator, "coef_"):
            weights = estimator.coef_[0]
        elif hasattr(estimator, "feature_log_prob_"):
            weights = estimator.feature_log_prob_[1] - estimator.feature_log_prob_[0]
        else:
            continue
        positive = np.argsort(weights)[-limit:][::-1]
        negative = np.argsort(weights)[:limit]
        explanations[label] = {
            "positive_terms": [
                {"term": str(feature_names[index]), "weight": float(weights[index])}
                for index in positive
            ],
            "negative_terms": [
                {"term": str(feature_names[index]), "weight": float(weights[index])}
                for index in negative
            ],
        }
    return explanations


def atomic_write_json(value: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    temporary_path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary_path.replace(path)


def main() -> None:
    if not QUALITY_REPORT.is_file():
        raise FileNotFoundError(f"Run scripts/prepare_dataset.py first; missing {QUALITY_REPORT}")

    quality = json.loads(QUALITY_REPORT.read_text(encoding="utf-8"))
    labels = sorted(quality["labels"])
    binarizer = MultiLabelBinarizer(classes=labels)
    binarizer.fit([labels])

    train_text, y_train = load_split(DATA_DIR / "train.csv", binarizer)
    validation_text, y_validation = load_split(DATA_DIR / "validation.csv", binarizer)
    test_text, y_test = load_split(DATA_DIR / "test.csv", binarizer)

    vectorizer = TfidfVectorizer(
        lowercase=True,
        ngram_range=(1, 2),
        min_df=2,
        max_features=150_000,
        sublinear_tf=True,
    )
    vectorizer_start = time.perf_counter()
    x_train = vectorizer.fit_transform(train_text)
    x_validation = vectorizer.transform(validation_text)
    vectorizer_seconds = time.perf_counter() - vectorizer_start

    candidates = {
        "complement_nb": OneVsRestClassifier(ComplementNB(alpha=0.5)),
        "balanced_logistic_c1": OneVsRestClassifier(
            LogisticRegression(
                class_weight="balanced",
                max_iter=500,
                random_state=2026,
                solver="liblinear",
                C=1.0,
            )
        ),
        "balanced_logistic_c0_25": OneVsRestClassifier(
            LogisticRegression(
                class_weight="balanced",
                max_iter=500,
                random_state=2026,
                solver="liblinear",
                C=0.25,
            )
        ),
        "balanced_logistic_c0_1": OneVsRestClassifier(
            LogisticRegression(
                class_weight="balanced",
                max_iter=500,
                random_state=2026,
                solver="liblinear",
                C=0.1,
            )
        ),
    }

    validation_results: dict[str, Any] = {}
    trained_models: dict[str, Any] = {}
    for name, classifier in candidates.items():
        fit_start = time.perf_counter()
        classifier.fit(x_train, y_train)
        fit_seconds = time.perf_counter() - fit_start
        train_probabilities = classifier.predict_proba(x_train)
        probabilities = classifier.predict_proba(x_validation)
        thresholds = tune_thresholds(y_validation, probabilities)
        train_predictions = train_probabilities >= thresholds
        predictions = probabilities >= thresholds
        validation_results[name] = {
            "algorithm": (
                "One-vs-rest Complement Naive Bayes, alpha=0.5"
                if name == "complement_nb"
                else f"One-vs-rest Logistic Regression, balanced class weights, C={classifier.estimator.C}, liblinear"
            ),
            "train_macro_f1": float(
                f1_score(y_train, train_predictions, average="macro", zero_division=0)
            ),
            "train_micro_f1": float(
                f1_score(y_train, train_predictions, average="micro", zero_division=0)
            ),
            "macro_f1": float(f1_score(y_validation, predictions, average="macro", zero_division=0)),
            "micro_f1": float(f1_score(y_validation, predictions, average="micro", zero_division=0)),
            "fit_seconds": fit_seconds,
            "thresholds": {
                label: float(threshold)
                for label, threshold in zip(labels, thresholds, strict=True)
            },
        }
        trained_models[name] = (classifier, thresholds)

    selected_name = max(
        validation_results,
        key=lambda name: (validation_results[name]["macro_f1"], validation_results[name]["micro_f1"]),
    )
    selected_classifier, selected_thresholds = trained_models[selected_name]

    inference_start = time.perf_counter()
    x_test = vectorizer.transform(test_text)
    test_probabilities = selected_classifier.predict_proba(x_test)
    inference_seconds = time.perf_counter() - inference_start
    test_metrics = evaluate(y_test, test_probabilities, selected_thresholds, labels)

    MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(
        {
            "vectorizer": vectorizer,
            "classifier": selected_classifier,
            "labels": labels,
            "thresholds": selected_thresholds,
            "source_dataset": quality["dataset"],
            "source_sha256": quality["source_sha256"],
            "split_method": quality["split_method"],
        },
        MODEL_PATH,
        compress=3,
    )

    report = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "dataset": quality["dataset"],
        "source_sha256": quality["source_sha256"],
        "source_rows": quality["source_rows"],
        "split_method": quality["split_method"],
        "train_rows": len(train_text),
        "validation_rows": len(validation_text),
        "test_rows": len(test_text),
        "languages": len(quality["languages"]),
        "class_labels": labels,
        "tfidf_feature_count": len(vectorizer.vocabulary_),
        "algorithms": {
            name: result["algorithm"] for name, result in validation_results.items()
        },
        "model_selection": "Highest validation macro F1, with validation micro F1 as tie-breaker",
        "validation_results": validation_results,
        "selected_model": selected_name,
        "test_metrics": test_metrics,
        "top_feature_weights": top_feature_weights(
            selected_classifier, vectorizer, labels
        ),
        "runtime": {
            "python": platform.python_version(),
            "scikit_learn": sklearn.__version__,
            "vectorizer_and_validation_transform_seconds": vectorizer_seconds,
            "selected_model_test_transform_and_inference_seconds": inference_seconds,
            "test_rows_per_second": len(test_text) / inference_seconds if inference_seconds else None,
        },
        "limitations": [
            "Labels are automatically generated by the source publisher and have not been independently reviewed.",
            "The 11 available categories do not include gaming, music, video, or adult-content classes.",
            "Thresholds are tuned on validation data; test data is kept separate for final evaluation.",
            "Hostname grouping reduces page-level leakage but does not guarantee registrable-domain separation across every subdomain.",
        ],
        "model_file": str(MODEL_PATH),
        "model_format_note": "Joblib artifacts must only be loaded from trusted sources.",
        "explanation_note": "Top positive/negative TF-IDF weights show learned text associations, not causal explanations.",
    }
    atomic_write_json(report, REPORT_PATH)
    print(
        json.dumps(
            {
                "selected_model": selected_name,
                "validation_results": validation_results,
                "test_metrics": {
                    key: value
                    for key, value in test_metrics.items()
                    if key != "per_label"
                },
                "per_label_test_f1": {
                    label: values["f1"]
                    for label, values in test_metrics["per_label"].items()
                },
                "runtime": report["runtime"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
