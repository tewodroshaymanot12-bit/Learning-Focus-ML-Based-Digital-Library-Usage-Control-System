from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pandas as pd
from sklearn.model_selection import GroupShuffleSplit
from scripts.text_processing import EMPTY_MARKERS, normalize_text as _normalize_text


ALLOWED_CATEGORIES = {
    "Chat",
    "Education",
    "Entertainment",
    "Government",
    "Health",
    "News",
    "Shop",
    "Technology",
    "Travel",
    "Uncategorized",
    "Work",
}
REQUIRED_COLUMNS = {"url", "title", "snippet", "language", "category"}
def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_url(value: Any) -> tuple[str, str] | None:
    raw_url = str(value).strip()
    if not raw_url or raw_url.casefold() in EMPTY_MARKERS:
        return None

    try:
        parsed = urlsplit(raw_url if "://" in raw_url else f"//{raw_url}")
        if parsed.scheme and parsed.scheme.lower() not in {"http", "https"}:
            return None
        hostname = parsed.hostname
        if not hostname:
            return None
        hostname = hostname.rstrip(".").encode("idna").decode("ascii").lower()
        if hostname.startswith("www."):
            hostname = hostname[4:]
        scheme = parsed.scheme.lower() or "https"
        canonical_key = f"{scheme}://{hostname}{parsed.path or '/'}"
    except (UnicodeError, ValueError):
        return None

    return hostname, canonical_key


def normalize_text(*values: Any) -> tuple[str, int, int, int]:
    return _normalize_text(*(value for value in values if not pd.isna(value)))


def parse_categories(value: Any) -> list[str]:
    if hasattr(value, "tolist"):
        value = value.tolist()
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("["):
            value = json.loads(stripped)
        else:
            value = [stripped]
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"Expected a list of category labels, got {type(value).__name__}")

    labels = sorted({str(label).strip() for label in value if str(label).strip()})
    unknown = set(labels) - ALLOWED_CATEGORIES
    if unknown:
        raise ValueError(f"Unexpected source labels: {sorted(unknown)}")
    return labels


def build_records(frame: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, int]]:
    missing_columns = REQUIRED_COLUMNS - set(frame.columns)
    if missing_columns:
        raise ValueError(f"Dataset is missing required columns: {sorted(missing_columns)}")

    has_meta_description = "meta_description" in frame.columns
    records: list[dict[str, Any]] = []
    dropped_invalid_url = 0
    dropped_empty_text = 0
    dropped_empty_labels = 0
    email_redactions = 0
    url_redactions = 0
    phone_redactions = 0
    seen_pages: set[str] = set()
    duplicate_pages = 0

    columns = ["url", "title", "snippet", "language", "category"]
    if has_meta_description:
        columns.append("meta_description")

    for row in frame[columns].itertuples(index=False, name=None):
        url, title, snippet, language, raw_labels, *optional = row
        normalized_url = normalize_url(url)
        if normalized_url is None:
            dropped_invalid_url += 1
            continue
        host, canonical_key = normalized_url
        if canonical_key in seen_pages:
            duplicate_pages += 1
            continue

        meta_description = optional[0] if optional else ""
        text, emails, urls, phones = normalize_text(title, snippet, meta_description)
        email_redactions += emails
        url_redactions += urls
        phone_redactions += phones
        if not text:
            dropped_empty_text += 1
            continue

        labels = parse_categories(raw_labels)
        if not labels:
            dropped_empty_labels += 1
            continue

        seen_pages.add(canonical_key)
        records.append(
            {
                "host": host,
                "language": str(language).strip().lower() or "und",
                "text": text,
                "labels": json.dumps(labels, ensure_ascii=False),
            }
        )

    clean = pd.DataFrame.from_records(records, columns=["host", "language", "text", "labels"])
    conflicting_text_rows = 0
    duplicate_text_rows = 0
    if not clean.empty:
        conflicting_text_mask = clean.groupby("text", sort=False)["labels"].transform("nunique") > 1
        conflicting_text_rows = int(conflicting_text_mask.sum())
        clean = clean.loc[~conflicting_text_mask].copy()
        duplicate_text_rows = int(clean["text"].duplicated().sum())
        clean = clean.drop_duplicates(subset=["text"], keep="first").reset_index(drop=True)

    dropped = {
        "invalid_url": dropped_invalid_url,
        "empty_text": dropped_empty_text,
        "empty_labels": dropped_empty_labels,
        "duplicate_canonical_page": duplicate_pages,
        "conflicting_duplicate_text_rows": conflicting_text_rows,
        "duplicate_text_rows": duplicate_text_rows,
        "email_redactions": email_redactions,
        "url_redactions": url_redactions,
        "phone_redactions": phone_redactions,
    }
    return clean, dropped


def split_by_host(
    clean: pd.DataFrame, seed: int = 2026
) -> dict[str, pd.DataFrame]:
    if clean.empty or clean["host"].nunique() < 3:
        raise ValueError("At least three unique hosts are required for grouped train/validation/test splits")

    indices = range(len(clean))
    groups = clean["host"].to_numpy()
    first_split = GroupShuffleSplit(n_splits=1, test_size=0.15, random_state=seed)
    train_validation_idx, test_idx = next(first_split.split(indices, groups=groups))

    validation_fraction = 0.15 / 0.85
    second_split = GroupShuffleSplit(
        n_splits=1, test_size=validation_fraction, random_state=seed + 1
    )
    train_relative_idx, validation_relative_idx = next(
        second_split.split(train_validation_idx, groups=groups[train_validation_idx])
    )

    splits = {
        "train": clean.iloc[train_validation_idx[train_relative_idx]].reset_index(drop=True),
        "validation": clean.iloc[train_validation_idx[validation_relative_idx]].reset_index(drop=True),
        "test": clean.iloc[test_idx].reset_index(drop=True),
    }
    host_sets = {name: set(part["host"]) for name, part in splits.items()}
    if (
        host_sets["train"] & host_sets["validation"]
        or host_sets["train"] & host_sets["test"]
        or host_sets["validation"] & host_sets["test"]
    ):
        raise RuntimeError("Host leakage detected between data splits")
    return splits


def make_report(
    source: pd.DataFrame,
    clean: pd.DataFrame,
    splits: dict[str, pd.DataFrame],
    dropped: dict[str, int],
    source_path: Path,
) -> dict[str, Any]:
    label_counts: Counter[str] = Counter()
    for labels in clean["labels"]:
        label_counts.update(json.loads(labels))

    split_summary: dict[str, Any] = {}
    for name, part in splits.items():
        counts: Counter[str] = Counter()
        for labels in part["labels"]:
            counts.update(json.loads(labels))
        split_summary[name] = {
            "rows": len(part),
            "unique_hosts": int(part["host"].nunique()),
            "label_assignments": dict(sorted(counts.items())),
            "languages": dict(sorted(part["language"].value_counts().items())),
        }

    source_empty_strings: dict[str, int] = {}
    for column in source.columns:
        if pd.api.types.is_string_dtype(source[column].dtype):
            values = source[column].fillna("").astype(str).str.strip().str.casefold()
            source_empty_strings[column] = int(values.isin(EMPTY_MARKERS).sum())

    return {
        "dataset": "tshasan/multi-label-web-categorization",
        "source_file": source_path.name,
        "source_sha256": file_sha256(source_path),
        "source_rows": len(source),
        "processed_rows": len(clean),
        "unique_hosts": int(clean["host"].nunique()),
        "labels": dict(sorted(label_counts.items())),
        "label_count_per_row": dict(
            sorted(Counter(len(json.loads(value)) for value in clean["labels"]).items())
        ),
        "languages": dict(sorted(clean["language"].value_counts().items())),
        "source_empty_strings": source_empty_strings,
        "dropped_or_redacted": dropped,
        "splits": split_summary,
        "split_method": "GroupShuffleSplit grouped by normalized hostname; seed 2026",
        "text_features": ["title", "snippet", "meta_description"],
        "privacy": "Derived data stores normalized host only; URL paths, queries, fragments, emails, and phone-like contact strings are removed from exported features.",
    }


def write_atomic_csv(frame: pd.DataFrame, path: Path) -> None:
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    frame.to_csv(temporary_path, index=False, encoding="utf-8")
    temporary_path.replace(path)


def main() -> None:
    parser = argparse.ArgumentParser(description="Clean and split the sourced web categorization dataset.")
    parser.add_argument(
        "--input",
        type=Path,
        default=Path("data/raw/cleaned_classified_data.parquet"),
    )
    parser.add_argument("--output-dir", type=Path, default=Path("data/processed"))
    args = parser.parse_args()

    if not args.input.is_file():
        raise FileNotFoundError(f"Dataset not found: {args.input}")

    source = pd.read_parquet(args.input)
    clean, dropped = build_records(source)
    if clean.empty:
        raise ValueError("No usable records remain after validation and cleaning")
    splits = split_by_host(clean)
    args.output_dir.mkdir(parents=True, exist_ok=True)

    for name, part in splits.items():
        write_atomic_csv(part, args.output_dir / f"{name}.csv")

    report = make_report(source, clean, splits, dropped, args.input)
    report_path = args.output_dir / "data_quality_report.json"
    temporary_report_path = report_path.with_suffix(".json.tmp")
    temporary_report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary_report_path.replace(report_path)
    print(json.dumps({key: report[key] for key in ("source_rows", "processed_rows", "unique_hosts", "labels", "label_count_per_row", "dropped_or_redacted", "splits")}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
