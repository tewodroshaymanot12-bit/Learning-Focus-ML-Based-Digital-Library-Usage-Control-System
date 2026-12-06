from __future__ import annotations

import hashlib
import urllib.request
from pathlib import Path


DATASET_URL = (
    "https://huggingface.co/datasets/tshasan/multi-label-web-categorization/"
    "resolve/main/cleaned_classified_data.parquet?download=true"
)
EXPECTED_SHA256 = "1b9098ee1fb794200a3d643728e50adb1d1582c7c140c5cf1246ca23b5c2952c"
OUTPUT_PATH = Path("data/raw/cleaned_classified_data.parquet")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> None:
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    if OUTPUT_PATH.exists():
        existing_hash = sha256_file(OUTPUT_PATH)
        if existing_hash == EXPECTED_SHA256:
            print(f"Dataset already present and verified: {OUTPUT_PATH}")
            return
        raise ValueError(
            f"Refusing to overwrite {OUTPUT_PATH}; its SHA-256 does not match the pinned source file"
        )

    temporary_path = OUTPUT_PATH.with_suffix(OUTPUT_PATH.suffix + ".download")
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(DATASET_URL, timeout=120) as response:
            content_type = response.headers.get_content_type()
            if content_type not in {"application/octet-stream", "application/vnd.apache.parquet"}:
                raise ValueError(f"Expected Parquet bytes, received content type {content_type}")
            with temporary_path.open("wb") as target:
                while chunk := response.read(1024 * 1024):
                    target.write(chunk)
                    digest.update(chunk)

        actual_hash = digest.hexdigest()
        if actual_hash != EXPECTED_SHA256:
            raise ValueError(
                f"Downloaded file SHA-256 mismatch: expected {EXPECTED_SHA256}, received {actual_hash}"
            )
        temporary_path.replace(OUTPUT_PATH)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()

    print(f"Downloaded and verified {OUTPUT_PATH} (SHA-256 {EXPECTED_SHA256})")


if __name__ == "__main__":
    main()
