"""Append-only request ledger. Historical rows are never rewritten or dropped."""
import csv
import os

LEDGER_COLUMNS = ["request_number", "timestamp_utc", "faculty_name", "query", "endpoint",
                  "http_status", "result_count", "paginated", "run_id", "retry_after", "error"]


def read_ledger(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def max_request_number(path):
    best = 0
    for row in read_ledger(path):
        try:
            best = max(best, int(row.get("request_number") or 0))
        except ValueError:
            pass
    return best


def append_ledger_rows(path, rows):
    """Append rows. Migrates an older header by adding columns (old rows get NA)."""
    rows = list(rows)
    if not rows:
        return
    path = str(path)
    existing_cols, existing = [], []
    if os.path.exists(path) and os.path.getsize(path) > 0:
        with open(path, encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            existing_cols, existing = list(reader.fieldnames or []), list(reader)
    cols = existing_cols + [c for c in LEDGER_COLUMNS if c not in existing_cols] if existing_cols else list(LEDGER_COLUMNS)
    if existing_cols and cols == existing_cols:
        with open(path, "a", encoding="utf-8", newline="") as handle:
            csv.DictWriter(handle, fieldnames=cols, extrasaction="ignore").writerows(
                {c: row.get(c, "NA") for c in cols} for row in rows)
        return
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        writer.writerows({c: (row[c] if c in row else "NA") for c in cols} for row in existing + rows)
    os.replace(tmp, path)
