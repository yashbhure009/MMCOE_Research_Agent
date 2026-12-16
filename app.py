"""MMCOE Google Scholar polling agent.

Maintains exactly two CSV data stores:
1. outputs/faculty_profiles.csv
2. outputs/faculty_publications.csv

Workflow:
- If faculty_profiles.csv contains profile_url -> use that URL directly.
- If profile_url is empty -> discover Scholar profile by name combinations and
  verify the @mmcoe.edu.in email.
- Fetch ALL publications available on the Scholar profile.
- Preserve all existing publication rows and add only genuinely new papers.
- Update citation counts for existing papers when the paper is seen again.
"""
from __future__ import annotations

import argparse
import re
import shutil
from pathlib import Path
from urllib.parse import urlsplit

import pandas as pd

from scholar_agent import PUBLICATION_COLUMNS, discover_faculty

ROOT = Path(__file__).resolve().parent
OUTPUT_DIR = ROOT / "outputs"
PROFILE_CSV = OUTPUT_DIR / "faculty_profiles.csv"
PUBLICATION_CSV = OUTPUT_DIR / "faculty_publications.csv"
BACKUP_DIR = OUTPUT_DIR / "backup"

IDENTIFIER_COLUMNS = [
    "Sr_No",
    "Scopus_ID",
    "Web_of_Science_ID",
    "ORCID_ID",
    "Vidwan_ID",
]


def _text(value) -> str:
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except Exception:
        pass
    return str(value).strip()


def _normalise_text(value: str) -> str:
    value = _text(value).lower()
    value = re.sub(r"\s+", " ", value)
    value = re.sub(r"[^\w\s]", "", value)
    return value.strip()


def _faculty_key(row: dict) -> str:
    # Sr. No. in faculty_publications.csv is a publication row number, NOT
    # a faculty identifier. Never use it for publication deduplication.
    # Use the faculty name so an existing paper can match a freshly fetched
    # Scholar paper even when the row number is different.
    name = _normalise_text(
        row.get("Name of Faculty")
        or row.get("faculty_name")
        or row.get("Name_of_Faculty")
    )
    return f"NAME::{name}"


def _paper_url_key(url: str) -> str:
    url = _text(url)
    if not url:
        return ""
    try:
        parts = urlsplit(url)
        return (f"{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path.rstrip('/')}?{parts.query}" if parts.query else f"{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path.rstrip('/')}")
    except Exception:
        return url.lower().strip().rstrip("/")


def _publication_key(row: dict) -> str:
    faculty = _faculty_key(row)
    url = _paper_url_key(row.get("URL of the research paper"))
    if url:
        return f"{faculty}::URL::{url}"

    title = _normalise_text(row.get("Title of paper"))
    year = _text(row.get("Month and Year of Paper Publication"))
    return f"{faculty}::TITLE::{title}::{year}"


def _read_csv(path: Path) -> pd.DataFrame:
    if not path.exists() or path.stat().st_size == 0:
        return pd.DataFrame()
    try:
        return pd.read_csv(path, dtype=str, keep_default_na=False)
    except Exception as exc:
        raise RuntimeError(f"Could not read {path}: {exc}") from exc


def _backup_once(path: Path) -> None:
    if not path.exists():
        return
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    destination = BACKUP_DIR / path.name
    if not destination.exists():
        shutil.copy2(path, destination)


def _profile_lookup(existing_profiles: pd.DataFrame) -> dict[str, dict]:
    lookup: dict[str, dict] = {}
    if existing_profiles.empty:
        return lookup
    for row in existing_profiles.to_dict("records"):
        lookup[_faculty_key(row)] = row
    return lookup


def _merge_profiles(existing: pd.DataFrame, fresh_rows: list[dict]) -> list[dict]:
    """Update profile rows without changing the user's CSV column structure."""
    merged: dict[str, dict] = {}

    if not existing.empty:
        for row in existing.to_dict("records"):
            merged[_faculty_key(row)] = row

    for row in fresh_rows:
        key = _faculty_key(row)
        old = merged.get(key, {})

        # Preserve every existing custom column (IDs, manually entered fields, etc.).
        combined = dict(old)
        combined.update(row)

        # If the run failed, never erase a previously saved URL/profile.
        if row.get("profile_status") in {
            "SERPAPI_ERROR",
            "NO_SCHOLAR_CANDIDATES",
            "NO_CONFIDENT_SCHOLAR_CANDIDATE",
            "PROFILE_EMAIL_NOT_CONFIRMED",
            "INVALID_SAVED_PROFILE_URL",
        }:
            for field in (
                "profile_name",
                "profile_url",
                "verified_email",
                "affiliation",
                "research_interests",
            ):
                if not _text(row.get(field)) and _text(old.get(field)):
                    combined[field] = old[field]

        merged[key] = combined

    return list(merged.values())


def _merge_publications(existing: pd.DataFrame, fresh_rows: list[dict]) -> tuple[list[dict], int, int]:
    """Keep ALL historical papers; add new papers; update citation counts."""
    merged: list[dict] = []
    index_by_key: dict[str, int] = {}
    added = 0
    updated = 0

    if not existing.empty:
        for row in existing.to_dict("records"):
            # Normalize old rows into the new 18-column format.
            normalized = {column: _text(row.get(column)) for column in PUBLICATION_COLUMNS}

            # Ignore completely blank/template rows. Otherwise a template
            # row can remain permanently at the top and make the first real
            # publication appear at Sr. No. 2.
            if not any(_text(value) for key, value in normalized.items() if key != "Sr. No."):
                continue

            key = _publication_key(normalized)
            if key not in index_by_key:
                index_by_key[key] = len(merged)
                merged.append(normalized)

    for row in fresh_rows:
        normalized = {column: _text(row.get(column)) for column in PUBLICATION_COLUMNS}
        key = _publication_key(normalized)

        if key not in index_by_key:
            index_by_key[key] = len(merged)
            merged.append(normalized)
            added += 1
        else:
            # Existing publication stays in the master CSV, but fields that
            # Scholar can refresh (especially citation count) are updated.
            idx = index_by_key[key]
            old = merged[idx]
            changed = False

            refreshable = [
                "Author(s)",
                "Journal/\n conference",
                "Name of Journal/ Conference",
                "Title of paper",
                "Month and Year of Paper Publication",
                "URL of the research paper",
                "Cite this ( plain Text)",
                "Number of Citations received till date",
            ]

            for field in refreshable:
                new_value = _text(normalized.get(field))
                if new_value and new_value != _text(old.get(field)):
                    old[field] = new_value
                    changed = True

            if changed:
                updated += 1

    # Re-number rows after merging.
    for number, row in enumerate(merged, start=1):
        row["Sr. No."] = str(number)

    return merged, added, updated


def _save_profiles(rows: list[dict]) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    if not rows:
        return

    # Keep the existing faculty_profiles structure whenever possible.
    columns = list(rows[0].keys())
    preferred = [
        "faculty_name", "profile_name", "profile_url", "verified_email",
        "affiliation", "research_interests", "citations", "citations_all",
        "citations_since_year", "h_index_all", "h_index_since_year",
        "i10_index_all", "i10_index_since_year", "citations_since_label",
        "profile_status", "search_query_used", "candidate_profiles", "error",
        "Sr_No", "Scopus_ID", "Web_of_Science_ID", "ORCID_ID", "Vidwan_ID",
    ]
    columns = [c for c in preferred if c in columns] + [c for c in columns if c not in preferred]
    pd.DataFrame(rows, columns=columns).to_csv(PROFILE_CSV, index=False, encoding="utf-8-sig")


def _save_publications(rows: list[dict]) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(rows, columns=PUBLICATION_COLUMNS)
    df.to_csv(PUBLICATION_CSV, index=False, encoding="utf-8-sig")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="MMCOE Scholar weekly polling agent: URL-first, all-publications, two CSV stores."
    )
    parser.add_argument("--limit", type=int, default=0, help="Faculty rows to process (0 = all).")
    parser.add_argument("--delay", type=float, default=1.0, help="Delay between SerpAPI requests.")
    parser.add_argument("--max-pages", type=int, default=100, help="Maximum Scholar publication pages per faculty.")
    args = parser.parse_args()

    if not PROFILE_CSV.exists():
        raise SystemExit(f"faculty_profiles.csv not found: {PROFILE_CSV}")

    profiles_df = _read_csv(PROFILE_CSV)
    if "faculty_name" not in profiles_df.columns:
        raise SystemExit("faculty_profiles.csv must contain a 'faculty_name' column.")

    total = len(profiles_df) if args.limit <= 0 else min(args.limit, len(profiles_df))
    profiles_df = profiles_df.head(total)

    existing_profiles = _read_csv(PROFILE_CSV)
    existing_publications = _read_csv(PUBLICATION_CSV)

    # Back up only the two maintained CSVs. Never overwrite an older backup.
    _backup_once(PROFILE_CSV)
    _backup_once(PUBLICATION_CSV)

    fresh_profiles: list[dict] = []
    fresh_publications: list[dict] = []
    matched = 0
    direct_count = 0
    discovery_count = 0

    print("\nMMCOE GOOGLE SCHOLAR AGENT — WEEKLY POLLING MODE", flush=True)
    print("Maintained CSVs: faculty_profiles.csv + faculty_publications.csv", flush=True)
    print("URL workflow: saved profile_url -> direct Scholar profile; empty URL -> name discovery + MMCOE email verification", flush=True)
    print(f"Faculty to process: {total}\n", flush=True)

    for completed, (_, row) in enumerate(profiles_df.iterrows(), start=1):
        faculty = row.to_dict()
        name = _text(faculty.get("faculty_name"))
        saved_url = _text(faculty.get("profile_url"))
        has_url = bool(saved_url)

        mode = "SAVED URL" if has_url else "NAME DISCOVERY"
        print(f"[{completed}/{total}] {mode}: {name}", flush=True)
        if has_url:
            print(f"  Using saved profile URL: {saved_url}", flush=True)

        if has_url:
            direct_count += 1
        else:
            discovery_count += 1

        profile, papers = discover_faculty(
            faculty,
            delay_seconds=max(0.0, args.delay),
            max_pages=max(1, args.max_pages),
        )

        # Preserve institutional identifiers already present in faculty_profiles.csv.
        for col in IDENTIFIER_COLUMNS:
            if _text(faculty.get(col)) and not _text(profile.get(col)):
                profile[col] = faculty.get(col)

        # If the profile came from a saved URL, preserve the user's manually
        # entered fields unless the fresh Scholar response has better data.
        for field in ("profile_name", "profile_url", "verified_email", "affiliation", "research_interests"):
            if not _text(profile.get(field)) and _text(faculty.get(field)):
                profile[field] = faculty.get(field)

        for paper in papers:
            for col in IDENTIFIER_COLUMNS:
                # Publication format is intentionally centralized; IDs are not
                # part of the 18-column publication CSV.
                pass

        fresh_profiles.append(profile)
        fresh_publications.extend(papers)

        if profile.get("profile_status") == "PROFILE_MATCHED":
            matched += 1
            print(
                f"  PROFILE MATCHED | publications fetched this run: {len(papers)} | "
                f"citations: {profile.get('citations_all') or 'N/A'} | "
                f"h-index: {profile.get('h_index_all') or 'N/A'} | "
                f"i10-index: {profile.get('i10_index_all') or 'N/A'}",
                flush=True,
            )
        else:
            print(f"  {profile.get('profile_status', 'UNKNOWN')}", flush=True)
            if profile.get("error"):
                print(f"  Details: {profile['error']}", flush=True)

        merged_profiles = _merge_profiles(existing_profiles, fresh_profiles)
        merged_publications, added, updated = _merge_publications(existing_publications, fresh_publications)
        _save_profiles(merged_profiles)
        _save_publications(merged_publications)

        print(
            f"  Publication store: total={len(merged_publications)} | new={added} | updated={updated}",
            flush=True,
        )
        print("  Progress saved.\n", flush=True)

    final_profiles = _merge_profiles(existing_profiles, fresh_profiles)
    final_publications, final_added, final_updated = _merge_publications(existing_publications, fresh_publications)
    _save_profiles(final_profiles)
    _save_publications(final_publications)

    print("RUN FINISHED", flush=True)
    print(f"Faculty processed: {len(fresh_profiles)}/{total}", flush=True)
    print(f"Direct saved-URL faculty: {direct_count}", flush=True)
    print(f"Empty-URL discovery faculty: {discovery_count}", flush=True)
    print(f"Matched profiles this run: {matched}", flush=True)
    print(f"New publications added: {final_added}", flush=True)
    print(f"Existing publications updated: {final_updated}", flush=True)
    print(f"Total publications stored: {len(final_publications)}", flush=True)
    print(f"Profiles CSV: {PROFILE_CSV}", flush=True)
    print(f"Publications CSV: {PUBLICATION_CSV}", flush=True)


if __name__ == "__main__":
    main()
