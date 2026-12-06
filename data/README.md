# Dataset Sources and Data Handling

## Multi-Label Web Page Classification Dataset

- **Publisher:** `tshasan` on Hugging Face
- **Source page:** https://huggingface.co/datasets/tshasan/multi-label-web-categorization
- **Source dataset:** [CC-Meta25-1M](https://huggingface.co/datasets/tshasan/CC-Meta25-1M), derived from Common Crawl's February 2025 crawl
- **License stated by publisher:** CC BY 4.0; attribute the dataset creator and source dataset. Review upstream rights before redistribution.
- **Collection date:** Downloaded 2026-11-21
- **Source file:** `raw/cleaned_classified_data.parquet`
- **Source file size:** 19,941,007 bytes
- **Format:** Parquet
- **Verified local rows:** 49,399 rows and 12 columns, confirmed from the downloaded Parquet file
- **Metadata discrepancy:** the README card front matter says 14,258 samples, while the Hugging Face dataset viewer/API and downloaded file say 49,399 rows. Use the verified file count and retain this discrepancy in provenance notes.
- **Schema:** `url`, `title`, `snippet`, `language`, `warc_id`, `content_type`, `server`, `warc_date`, `meta_description`, `category`, `title_length`, and `url_length`
- **Labels:** News, Entertainment, Shop, Chat, Education, Government, Health, Technology, Work, Travel, Uncategorized
- **Label origin:** The card says labels were automatically assigned using ChatGPT-4o-mini, while its acknowledgments also mention DeepSeek-v3. The exact model attribution is unclear, and labels have not been independently reviewed.
- **Limitations:** Potential noisy or multi-label annotations, multilingual representation, boilerplate and missing text, possible duplicates, and possible class imbalance. It covers some broad interests but does not directly cover all requested categories such as gaming, music, or adult content. The data must not be presented as human-verified ground truth.
- **Use in this project:** Candidate training/evaluation source for web-page text categorization, subject to quality review. Not a source of security/threat labels.

## Phase 4 Processing Results

- **Source checksum (SHA-256):** `1b9098ee1fb794200a3d643728e50adb1d1582c7c140c5cf1246ca23b5c2952c`
- **Source records:** 49,399
- **Processed records:** 41,612 across 33,864 normalized hosts
- **Split sizes:** 29,101 train; 6,364 validation; 6,147 test
- **Split method:** deterministic `GroupShuffleSplit`, grouped by normalized hostname (seed 2026); no hostname occurs in more than one split
- **Records removed:** 5,461 repeated canonical pages, 1,542 rows whose exact text had conflicting labels, 725 same-label duplicate texts, and 59 rows with no usable text; no invalid URLs or empty labels
- **Label assignments:** Entertainment 14,895; Education 13,048; Technology 9,394; Shop 8,286; Uncategorized 7,351; Government 4,370; News 3,632; Health 3,509; Work 3,315; Chat 3,140; Travel 2,184
- **Multilabel rows:** 15,290 with one label, 21,132 with two, and 5,190 with three
- **Language:** 55 language codes remain; 14,793 processed rows are English
- **Empty source fields:** `content_type` and `server` are empty for all 49,399 rows; `meta_description` is empty for 27,085 rows
- **Text cleanup counts:** 3,678 emails, 5,605 URL-like references, and 18,472 phone-like sequences removed from derived text

The prepared files are `processed/train.csv`, `processed/validation.csv`, `processed/test.csv`, and `processed/data_quality_report.json`. They are generated locally and ignored by Git along with the raw download. The pipeline retains only normalized hostnames, removes URL paths/queries/fragments from text, redacts common contact patterns, and uses title/snippet/meta-description as text features. Host grouping reduces leakage but does not guarantee registrable-domain separation across all subdomains.

Run the pipeline from the project directory with:

```powershell
python -m pip install -r requirements.txt
python -m scripts.prepare_dataset
python -m scripts.train_models
```

Do not treat the auto-generated labels as verified truth or combine them with security-intelligence labels. Review false-label risks and underrepresented languages/categories before model training.
