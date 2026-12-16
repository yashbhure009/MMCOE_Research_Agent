from __future__ import annotations

import os
import re
import time
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urlsplit, parse_qs

import requests

SERPAPI_URL = "https://serpapi.com/search.json"
INSTITUTIONAL_DOMAIN = "mmcoe.edu.in"


@dataclass
class FacultyProfile:
    faculty_name: str
    profile_name: str = ""
    profile_url: str = ""
    verified_email: str = ""
    affiliation: str = ""
    research_interests: str = ""
    citations: str = ""
    citations_all: str = ""
    citations_since_year: str = ""
    h_index_all: str = ""
    h_index_since_year: str = ""
    i10_index_all: str = ""
    i10_index_since_year: str = ""
    citations_since_label: str = ""
    profile_status: str = ""
    search_query_used: str = ""
    candidate_profiles: str = ""
    error: str = ""


# Exact column names required by the user's combined-central format 26-27.
PUBLICATION_COLUMNS = [
    "Sr. No.",
    "Name of Department",
    "Name of Faculty",
    "Author(s)",
    "Journal/\n conference",
    "National/\n International",
    "Name of Journal/ Conference",
    "Title of paper",
    "Volume & Issue number, Page number",
    "Month and Year of Paper Publication",
    "URL of Journal/Conference",
    "URL of the research paper",
    "ISSN/ISBN Number",
    "Q1/Q2/Q3/Q4",
    "Impact Factor",
    "Is Journal/conference Indexed",
    "Cite this ( plain Text)",
    "Number of Citations received till date",
]


def _api_key() -> str:
    key = os.getenv("SERPAPI_API_KEY", "").strip()
    if not key:
        raise RuntimeError(
            "SERPAPI_API_KEY is not set. Set it before running, for example: "
            "set SERPAPI_API_KEY=YOUR_KEY on Windows."
        )
    return key


def _get(params: dict[str, Any], timeout: int = 60) -> dict[str, Any]:
    params = dict(params)
    params["api_key"] = _api_key()
    response = requests.get(SERPAPI_URL, params=params, timeout=timeout)

    if response.status_code == 429:
        raise RuntimeError(
            "HTTP 429 Too Many Requests. SerpAPI search quota/rate limit was reached."
        )

    response.raise_for_status()
    data = response.json()
    if data.get("error"):
        raise RuntimeError(f"SerpAPI error: {data['error']}")
    return data


def _text(value: Any) -> str:
    """Return a clean string for optional CSV/API values."""
    if value is None:
        return ""
    if isinstance(value, float) and value != value:
        return ""
    return str(value).strip()


def _normalise_text(value: Any) -> str:
    """Normalize text for publication deduplication."""
    value = _text(value).lower()
    value = re.sub(r"\s+", " ", value)
    value = re.sub(r"[^\w\s]", "", value)
    return value.strip()


def _safe_str(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return "; ".join(_safe_str(x) for x in value if _safe_str(x))
    if isinstance(value, dict):
        return str(value)
    return str(value).strip()


def _normalise_name(value: str) -> str:
    value = re.sub(r"\b(?:dr|prof|mr|mrs|ms|miss)\.?\b", " ", value or "", flags=re.I)
    value = re.sub(r"[^a-zA-Z0-9 ]+", " ", value)
    return " ".join(value.lower().split())


def _name_score(target: str, candidate: str) -> float:
    a = set(_normalise_name(target).split())
    b = set(_normalise_name(candidate).split())
    if not a or not b:
        return 0.0
    return len(a & b) / len(a)


def _domain_from_email_text(text: str) -> str:
    text = text or ""
    if "@" in text:
        return text.rsplit("@", 1)[-1].strip().lower().rstrip(".,;)")
    lower = text.lower()
    for marker in ("verified email at ", "email at "):
        if marker in lower:
            return text[lower.index(marker) + len(marker):].split()[0].lower().rstrip(".,;)")
    return ""


def _author_id_from_link(link: str) -> str:
    link = link or ""
    try:
        query = parse_qs(urlsplit(link).query)
        if query.get("user"):
            return query["user"][0]
    except Exception:
        pass
    match = re.search(r"[?&]user=([^&]+)", link)
    return match.group(1) if match else ""


def _add_candidate(store: dict[str, dict[str, str]], item: dict[str, Any], fallback_name: str = "") -> None:
    if not isinstance(item, dict):
        return

    author_id = _safe_str(item.get("author_id") or item.get("id")).strip()
    link = _safe_str(item.get("link") or item.get("profile_url") or item.get("author_link"))
    if not author_id:
        author_id = _author_id_from_link(link)
    if not author_id:
        return

    name = _safe_str(item.get("name") or item.get("profile_name") or fallback_name)
    email = _safe_str(item.get("email") or item.get("verified_email"))
    affiliation = _safe_str(item.get("affiliations") or item.get("affiliation"))
    interests = item.get("interests") or []
    if isinstance(interests, list):
        interest_names = []
        for interest in interests:
            if isinstance(interest, dict):
                interest_names.append(_safe_str(interest.get("title") or interest.get("name")))
            else:
                interest_names.append(_safe_str(interest))
        interests_text = "; ".join(x for x in interest_names if x)
    else:
        interests_text = _safe_str(interests)

    existing = store.get(author_id, {})
    store[author_id] = {
        "profile_name": name or existing.get("profile_name", ""),
        "profile_url": link or existing.get("profile_url", ""),
        "author_id": author_id,
        "verified_email": email or existing.get("verified_email", ""),
        "email_domain": _domain_from_email_text(email) or existing.get("email_domain", ""),
        "affiliation": affiliation or existing.get("affiliation", ""),
        "research_interests": interests_text or existing.get("research_interests", ""),
        "search_query_used": _safe_str(item.get("search_query_used") or existing.get("search_query_used", "")),
    }


def find_author_profiles(data: dict[str, Any], faculty_name: str = "") -> list[dict[str, str]]:
    store: dict[str, dict[str, str]] = {}

    for item in data.get("profiles") or []:
        _add_candidate(store, item, faculty_name)

    for item in data.get("organic_results") or []:
        if not isinstance(item, dict):
            continue

        author = item.get("author")
        if isinstance(author, dict):
            _add_candidate(store, author, faculty_name)

        pub_info = item.get("publication_info") or {}
        authors = pub_info.get("authors") if isinstance(pub_info, dict) else None
        if isinstance(authors, list):
            for author_item in authors:
                _add_candidate(store, author_item, faculty_name)

        if isinstance(item.get("authors"), list):
            for author_item in item["authors"]:
                _add_candidate(store, author_item, faculty_name)

    candidates = list(store.values())
    candidates.sort(key=lambda p: _name_score(faculty_name, p.get("profile_name", "")), reverse=True)
    return candidates


def choose_mmcoe_profile(profiles: list[dict[str, str]], faculty_name: str = "") -> tuple[dict[str, str] | None, str]:
    if not profiles:
        return None, "NO_SCHOLAR_CANDIDATES"

    ranked = sorted(
        profiles,
        key=lambda p: _name_score(faculty_name, p.get("profile_name", "")),
        reverse=True,
    )

    verified = [
        p for p in ranked
        if p.get("email_domain", "").lower() == INSTITUTIONAL_DOMAIN
    ]
    if verified:
        return verified[0], "PROFILE_MATCHED"

    # For discovery only, allow abbreviated Scholar names; the author page
    # is still verified against @mmcoe.edu.in before accepting the profile.
    if ranked and _name_score(faculty_name, ranked[0].get("profile_name", "")) >= 0.33:
        return ranked[0], "CANDIDATE_SELECTED_FOR_VERIFICATION"

    return None, "NO_CONFIDENT_SCHOLAR_CANDIDATE"


def _metric_rows(author: dict[str, Any]) -> tuple[str, str, str, str, str, str, str]:
    result = {
        "citations_all": "",
        "citations_since": "",
        "h_index_all": "",
        "h_index_since": "",
        "i10_index_all": "",
        "i10_index_since": "",
        "since_label": "",
    }

    def extract(block: Any, metric: str) -> None:
        if not isinstance(block, dict):
            return
        all_value = _safe_str(block.get("all"))
        since_value = _safe_str(
            block.get("since_year") or block.get("since") or block.get("sinceYear")
        )
        if all_value:
            result[f"{metric}_all"] = all_value
        if since_value:
            result[f"{metric}_since"] = since_value
        label = _safe_str(block.get("since_label") or block.get("since_year_label"))
        if label:
            result["since_label"] = label

    cited_by = author.get("cited_by") or {}
    if isinstance(cited_by, dict):
        for row in cited_by.get("table") or []:
            if isinstance(row, dict):
                for metric in ("citations", "h_index", "i10_index"):
                    extract(row.get(metric), metric)
        for metric in ("citations", "h_index", "i10_index"):
            extract(cited_by.get(metric), metric)
        if not result["since_label"]:
            result["since_label"] = _safe_str(cited_by.get("since_year") or cited_by.get("since"))

    for metric in ("citations", "h_index", "i10_index"):
        extract(author.get(metric), metric)

    if not result["citations_all"]:
        result["citations_all"] = _safe_str(
            author.get("citation_count") or author.get("citations_count")
        )

    return (
        result["citations_all"],
        result["citations_since"],
        result["h_index_all"],
        result["h_index_since"],
        result["i10_index_all"],
        result["i10_index_since"],
        result["since_label"],
    )


def parse_author_profile(data: dict[str, Any], faculty_name: str, selected: dict[str, str]) -> FacultyProfile:
    author = data.get("author") or {}
    metrics = _metric_rows(author)

    email = _safe_str(author.get("email") or selected.get("verified_email"))
    affiliation = _safe_str(author.get("affiliations") or author.get("affiliation") or selected.get("affiliation"))
    interests = author.get("interests") or selected.get("research_interests") or []
    if isinstance(interests, list):
        interests_text = "; ".join(
            _safe_str(x.get("title") if isinstance(x, dict) else x)
            for x in interests
            if _safe_str(x.get("title") if isinstance(x, dict) else x)
        )
    else:
        interests_text = _safe_str(interests)

    profile_url = _safe_str(author.get("link") or selected.get("profile_url"))
    profile_name = _safe_str(author.get("name") or selected.get("profile_name"))

    return FacultyProfile(
        faculty_name=faculty_name,
        profile_name=profile_name,
        profile_url=profile_url,
        verified_email=email,
        affiliation=affiliation,
        research_interests=interests_text,
        citations=metrics[0],
        citations_all=metrics[0],
        citations_since_year=metrics[1],
        h_index_all=metrics[2],
        h_index_since_year=metrics[3],
        i10_index_all=metrics[4],
        i10_index_since_year=metrics[5],
        citations_since_label=metrics[6],
        profile_status="PROFILE_MATCHED",
    )


def _department_from_affiliation(affiliation: str) -> str:
    """Best-effort department extraction from the saved faculty profile."""
    text = _safe_str(affiliation)
    match = re.search(r"Department\s+of\s+([^,;|]+)", text, flags=re.I)
    if match:
        return f"Department of {match.group(1).strip()}"

    match = re.search(r"Department\s+([^,;|]+)", text, flags=re.I)
    if match:
        value = match.group(1).strip()
        if value:
            return value if value.lower().startswith("department") else f"Department {value}"
    return ""


def _publication_summary(article: dict[str, Any]) -> str:
    info = article.get("publication_info") or {}
    if isinstance(info, dict):
        return _safe_str(info.get("summary"))
    return ""


def _extract_venue(summary: str) -> str:
    """Extract the venue portion from Scholar's 'Author - Venue, year' summary."""
    text = _safe_str(summary)
    if " - " in text:
        text = text.split(" - ", 1)[1]
    text = re.sub(r",?\s*(?:19|20)\d{2}\b.*$", "", text).strip(" ,;.")
    return text


def _extract_year(article: dict[str, Any], summary: str) -> str:
    year = _safe_str(article.get("year"))
    if year:
        return year
    years = re.findall(r"\b(?:19|20)\d{2}\b", summary)
    return years[-1] if years else ""


def _citation_text(authors: str, title: str, venue: str, year: str) -> str:
    pieces = [x for x in (authors, f'"{title}"' if title else "", venue, year) if x]
    return ", ".join(pieces)


def parse_publications(
    data: dict[str, Any],
    faculty_name: str,
    profile_name: str,
    profile_url: str,
    affiliation: str = "",
) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    articles = data.get("articles") or data.get("organic_results") or []
    department = _department_from_affiliation(affiliation)

    for article in articles:
        if not isinstance(article, dict):
            continue

        title = _safe_str(article.get("title"))
        if not title:
            continue

        publication_info = article.get("publication_info") or {}
        authors = _safe_str(article.get("authors"))
        if not authors and isinstance(publication_info, dict):
            authors = _safe_str(publication_info.get("authors"))

        summary = _publication_summary(article)
        venue = _safe_str(article.get("publication")) or _extract_venue(summary)
        year = _extract_year(article, summary)

        cited = article.get("cited_by")
        if isinstance(cited, dict):
            cited = cited.get("value")
        cited = _safe_str(cited)

        paper_url = _safe_str(article.get("link") or article.get("publication_link"))
        journal_type = ""
        lower_venue = venue.lower()
        if "conference" in lower_venue or "proceedings" in lower_venue:
            journal_type = "Conference"
        elif venue:
            journal_type = "Journal"

        rows.append({
            "Sr. No.": "",
            "Name of Department": department,
            "Name of Faculty": faculty_name,
            "Author(s)": authors,
            "Journal/\n conference": journal_type,
            "National/\n International": "",
            "Name of Journal/ Conference": venue,
            "Title of paper": title,
            "Volume & Issue number, Page number": "",
            "Month and Year of Paper Publication": year,
            "URL of Journal/Conference": "",
            "URL of the research paper": paper_url,
            "ISSN/ISBN Number": "",
            "Q1/Q2/Q3/Q4": "",
            "Impact Factor": "",
            "Is Journal/conference Indexed": "",
            "Cite this ( plain Text)": _citation_text(authors, title, venue, year),
            "Number of Citations received till date": cited,
        })

    return rows


def _fetch_author_page(author_id: str, start: int = 0) -> dict[str, Any]:
    # SerpAPI/Google Scholar author pagination is safest in 20-result
    # pages. Some responses silently cap larger "num" values, so using
    # num=20 and advancing start by 20 prevents us from skipping papers.
    return _get({
        "engine": "google_scholar_author",
        "author_id": author_id,
        "hl": "en",
        "num": 20,
        "start": start,
    })


def _collect_all_publications(
    author_id: str,
    faculty_name: str,
    profile_name: str,
    profile_url: str,
    affiliation: str = "",
    delay_seconds: float = 1.0,
    max_pages: int = 100,
) -> list[dict[str, str]]:
    """
    Collect EVERY publication visible on the Scholar author profile.

    Important:
    - Request only 20 papers per API call.
    - Move through start=0,20,40,60,... .
    - Do not assume that num=100 was honoured by SerpAPI.
    - Also honour SerpAPI's explicit next-page start when available.
    - Deduplicate papers across pages.
    """

    all_rows: list[dict[str, str]] = []
    seen: set[str] = set()
    seen_page_signatures: set[str] = set()

    start = 0
    page_no = 0

    while page_no < max_pages:
        page_no += 1

        print(
            f"    Fetching publications page {page_no} (start={start})...",
            flush=True,
        )

        data = _fetch_author_page(author_id, start=start)

        articles = data.get("articles") or []
        if not articles:
            # Some SerpAPI responses can expose the list under organic_results.
            articles = data.get("organic_results") or []

        batch = parse_publications(
            {**data, "articles": articles},
            faculty_name,
            profile_name,
            profile_url,
            affiliation,
        )

        print(
            f"    Raw articles returned by SerpAPI: {len(articles)} | "
            f"parsed publications: {len(batch)}",
            flush=True,
        )

        if not batch:
            print("    No more publications returned.", flush=True)
            break

        # Detect the same page being returned again.
        signature_parts = []
        for row in batch[:3]:
            signature_parts.append(
                (
                    row.get("URL of the research paper", "")
                    or row.get("Title of paper", "")
                ).strip().lower()
            )
        page_signature = "||".join(signature_parts)

        if page_signature and page_signature in seen_page_signatures:
            print(
                "    Same publication page returned again. Stopping pagination.",
                flush=True,
            )
            break

        if page_signature:
            seen_page_signatures.add(page_signature)

        added = 0

        for row in batch:
            url = _safe_str(row.get("URL of the research paper")).lower().rstrip("/")
            title = _normalise_text(row.get("Title of paper"))
            year = _safe_str(row.get("Month and Year of Paper Publication"))

            if url:
                key = f"URL::{url}"
            else:
                key = f"TITLE::{title}::{year}"

            if key in seen:
                continue

            seen.add(key)
            all_rows.append(row)
            added += 1

        print(
            f"    Publications on page: {len(batch)} | "
            f"New: {added} | Total collected: {len(all_rows)}",
            flush=True,
        )

        # If we received a page but every paper was already seen, pagination
        # is looping; stop rather than repeatedly requesting the same data.
        if added == 0:
            print(
                "    No new publications on this page. "
                "Finished collecting publications.",
                flush=True,
            )
            break

        # -------------------------------------------------------------
        # Determine the next page.
        #
        # SerpAPI may provide:
        #   serpapi_pagination.next
        #   serpapi_pagination.next_link
        #
        # We primarily advance by 20 because this is reliable even when
        # the response does not expose a next link.
        # -------------------------------------------------------------
        pagination = data.get("serpapi_pagination") or {}

        next_start = None

        for key in ("next_start",):
            value = pagination.get(key)
            if value is not None:
                try:
                    next_start = int(value)
                    break
                except (TypeError, ValueError):
                    pass

        if next_start is None:
            next_url = pagination.get("next") or pagination.get("next_link")
            if next_url:
                try:
                    from urllib.parse import parse_qs, urlsplit

                    query = parse_qs(urlsplit(next_url).query)
                    if query.get("start"):
                        next_start = int(query["start"][0])
                except (TypeError, ValueError, IndexError):
                    next_start = None

        if next_start is None:
            next_start = start + 20

        if next_start <= start:
            print("    Invalid next-page position. Stopping.", flush=True)
            break

        # If fewer than 20 results came back, this is normally the last page.
        # We still allow one explicit next page if SerpAPI supplied one.
        if len(batch) < 20 and not (
            pagination.get("next") or pagination.get("next_link")
        ):
            print("    Fewer than 20 publications returned. Reached the end.", flush=True)
            break

        start = next_start

        if delay_seconds > 0:
            time.sleep(delay_seconds)

    print(
        f"    Finished publication collection: "
        f"{len(all_rows)} total publication(s).",
        flush=True,
    )

    return all_rows

def _search_queries(name: str) -> list[dict[str, str]]:
    clean = re.sub(r"\b(?:Dr|Prof|Mr|Mrs|Ms|Miss)\b\.?", " ", name, flags=re.I)
    clean = re.sub(r"[^a-zA-Z0-9\s]", " ", clean)
    clean = " ".join(clean.split())
    parts = clean.split()
    queries: list[dict[str, str]] = []

    def add(q: str, author: str | None = None) -> None:
        item = {"q": q}
        if author:
            item["author"] = author
        if item not in queries:
            queries.append(item)

    if clean:
        add(f'"{clean}" MMCOE')
        add(f'"{clean}" "mmcoe.edu.in"')
        add(clean, clean)
        add(f"{clean} MMCOE Pune")

    if len(parts) >= 2:
        first_last = f"{parts[0]} {parts[-1]}"
        add(f'"{first_last}" MMCOE')
        add(f'"{first_last}" "mmcoe.edu.in"')
        add(first_last, first_last)
        add(f"{first_last} MMCOE Pune")
        add(f'"{parts[-1]}" MMCOE "mmcoe.edu.in"')

    return queries


def _profile_from_saved_url(
    faculty: dict[str, Any],
    delay_seconds: float = 1.0,
    max_pages: int = 100,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Use a manually verified/saved Scholar URL. No name search and no email verification."""
    name = _safe_str(faculty.get("faculty_name") or faculty.get("Name_of_Faculty"))
    saved_url = _safe_str(faculty.get("profile_url"))
    selected = {
        "profile_url": saved_url,
        "profile_name": _safe_str(faculty.get("profile_name")),
        "verified_email": _safe_str(faculty.get("verified_email")),
        "affiliation": _safe_str(faculty.get("affiliation")),
        "research_interests": _safe_str(faculty.get("research_interests")),
    }
    author_id = _author_id_from_link(saved_url)
    if not author_id:
        profile = asdict(FacultyProfile(faculty_name=name))
        profile["profile_url"] = saved_url
        profile["profile_name"] = selected["profile_name"]
        profile["affiliation"] = selected["affiliation"]
        profile["research_interests"] = selected["research_interests"]
        profile["verified_email"] = selected["verified_email"]
        profile["profile_status"] = "INVALID_SAVED_PROFILE_URL"
        profile["search_query_used"] = "SAVED_PROFILE_URL"
        profile["error"] = "Could not extract Scholar author ID from profile_url."
        return profile, []

    data = _fetch_author_page(author_id, start=0)
    profile = asdict(parse_author_profile(data, name, selected))

    # Preserve manually entered values if Scholar omits them in the response.
    for field in ("profile_name", "verified_email", "affiliation", "research_interests"):
        if not profile.get(field):
            profile[field] = selected[field]

    # Preserve the exact saved URL supplied by the user.
    profile["profile_url"] = saved_url
    profile["search_query_used"] = "SAVED_PROFILE_URL"
    profile["profile_status"] = "PROFILE_MATCHED"

    publications = _collect_all_publications(
        author_id=author_id,
        faculty_name=name,
        profile_name=profile.get("profile_name", ""),
        profile_url=saved_url,
        affiliation=profile.get("affiliation", ""),
        delay_seconds=max(0.0, delay_seconds),
        max_pages=max(1, max_pages),
    )
    return profile, publications


def discover_faculty(
    faculty: dict[str, Any],
    delay_seconds: float = 1.0,
    max_pages: int = 100,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """URL-first workflow; only empty profile_url rows use name discovery."""
    name = _safe_str(faculty.get("faculty_name") or faculty.get("Name_of_Faculty"))

    if not name:
        return asdict(FacultyProfile(faculty_name="", profile_status="INVALID_FACULTY_NAME")), []

    saved_url = _safe_str(faculty.get("profile_url"))

    # ---------------------------------------------------------
    # IMPORTANT: SAVED URL EXISTS -> DIRECT PROFILE ACCESS.
    # No Scholar name search. No email verification required.
    # ---------------------------------------------------------
    if saved_url:
        print("  Saved profile URL found -> using URL directly.", flush=True)
        try:
            profile, papers = _profile_from_saved_url(faculty, delay_seconds=delay_seconds, max_pages=max_pages)
            return profile, papers
        except Exception as exc:
            profile = asdict(FacultyProfile(faculty_name=name))
            profile.update({
                "profile_name": _safe_str(faculty.get("profile_name")),
                "profile_url": saved_url,
                "verified_email": _safe_str(faculty.get("verified_email")),
                "affiliation": _safe_str(faculty.get("affiliation")),
                "research_interests": _safe_str(faculty.get("research_interests")),
                "profile_status": "SERPAPI_ERROR",
                "search_query_used": "SAVED_PROFILE_URL",
                "error": f"{type(exc).__name__}: {exc}",
            })
            return profile, []

    # ---------------------------------------------------------
    # NO URL -> perform name combinations and verify MMCOE email.
    # ---------------------------------------------------------
    empty_profile = asdict(FacultyProfile(faculty_name=name))
    try:
        all_candidates: dict[str, dict[str, str]] = {}
        last_error = ""

        for query_params in _search_queries(name):
            try:
                data = _get({"engine": "google_scholar", "hl": "en", "num": 20, **query_params})
                candidates = find_author_profiles(data, name)
                for candidate in candidates:
                    candidate["search_query_used"] = str(query_params)
                    _add_candidate(all_candidates, candidate, name)

                print(f"  Search: {query_params}", flush=True)
                print(f"  Author candidates found: {len(candidates)}", flush=True)

                # Once we have an MMCOE candidate, stop discovery and use it.
                mmcoe_candidates = [
                    c for c in all_candidates.values()
                    if c.get("email_domain", "").lower() == INSTITUTIONAL_DOMAIN
                ]
                if mmcoe_candidates:
                    break

                time.sleep(max(0.0, delay_seconds))
            except RuntimeError as exc:
                last_error = str(exc)
                print(f"  Search failed: {query_params} | {exc}", flush=True)
                if "429" in str(exc):
                    # Do not burn more quota after an explicit rate/quota error.
                    break

        candidates = list(all_candidates.values())
        candidates.sort(key=lambda p: _name_score(name, p.get("profile_name", "")), reverse=True)
        selected, status = choose_mmcoe_profile(candidates, name)

        if not selected:
            empty_profile["profile_status"] = status
            empty_profile["candidate_profiles"] = " | ".join(
                f'{c.get("profile_name", "")} ({c.get("email_domain", "email not shown")})'
                for c in candidates
            )
            empty_profile["error"] = last_error
            return empty_profile, []

        author_id = selected["author_id"]
        author_data = _fetch_author_page(author_id, start=0)
        author = author_data.get("author") or {}
        author_email = _safe_str(author.get("email") or selected.get("verified_email"))
        author_domain = _domain_from_email_text(author_email)

        if author_domain != INSTITUTIONAL_DOMAIN:
            profile = asdict(parse_author_profile(author_data, name, selected))
            profile["profile_status"] = "PROFILE_EMAIL_NOT_CONFIRMED"
            profile["candidate_profiles"] = " | ".join(
                f'{c.get("profile_name", "")} ({c.get("email_domain", "email not shown")})'
                for c in candidates
            )
            return profile, []

        profile = asdict(parse_author_profile(author_data, name, selected))
        profile["search_query_used"] = selected.get("search_query_used", "")
        publications = _collect_all_publications(
            author_id=author_id,
            faculty_name=name,
            profile_name=profile["profile_name"],
            profile_url=profile["profile_url"],
            affiliation=profile.get("affiliation", ""),
            delay_seconds=max(0.0, delay_seconds),
            max_pages=max_pages,
        )
        return profile, publications

    except KeyboardInterrupt:
        empty_profile["profile_status"] = "STOPPED_BY_USER"
        return empty_profile, []
    except Exception as exc:
        empty_profile["profile_status"] = "SERPAPI_ERROR"
        empty_profile["error"] = f"{type(exc).__name__}: {exc}"
        return empty_profile, []
