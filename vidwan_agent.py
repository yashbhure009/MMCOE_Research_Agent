"""
vidwan_agent.py - Vidwan agent for the MMCOE Faculty Publications pipeline.

INPUT : faculty_master.csv   (Name_of_Faculty, Scopus_ID, Web_of_Science_ID, ORCID_ID, Vidwan_ID,
                              optional: Department, Name_Variants)
OUTPUT: vidwan_output/vidwan_publications_<date>.xlsx   (nothing else is written by default)

Excel sheets
  1. combined-central format 26-27   accepted papers, exactly the college column format
  2. Needs Review                    same columns + the reason a human must look
  3. Accepted Evidence               why each accepted paper was accepted
  4. Faculty Summary                 per faculty: papers Vidwan declares vs papers captured
  5. Run Log

How a paper is decided (nothing is ever silently dropped):
  * Only the Vidwan ID in the CSV is opened. The agent NEVER searches Vidwan by name, so another
    "Kalpana Thakre" can not be pulled in.
  * Profile check: name on the page must match the CSV name AND the page must show MMCOE
    or the same ORCID / Scopus / WoS id. A different ORCID on the page = mismatch.
  * Paper check: the paper is looked up in Crossref; the faculty must appear in the real author
    list under any name format (First Last, Last First, Last, First, initials, K.S. Thakre,
    KS Thakre, spelling variants). Weak name matches (initials only) need corroboration
    (ORCID record, MMCOE affiliation, or another MMCOE faculty as co-author).

Setup:  pip install playwright requests openpyxl rapidfuzz
        playwright install chromium
Run  :  python vidwan_agent.py                       (all faculty in the CSV)
        python vidwan_agent.py --only 416635         (one faculty: Vidwan ID or part of the name)
        python vidwan_agent.py --since 2026-07-01    (only papers published in A.Y. 2026-27)
        python vidwan_agent.py --daily 02:00         (stay running, run every day at 02:00)
"""
import argparse, csv, hashlib, html as htmllib, json, os, re, sqlite3, time, unicodedata
import datetime as dt
from pathlib import Path
from urllib.parse import unquote

import requests
from rapidfuzz import fuzz
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

PROFILE_URL = "https://vidwan.inflibnet.ac.in/profile/{}"
CROSSREF = "https://api.crossref.org/works"
ORCID_WORKS = "https://pub.orcid.org/v3.0/{}/works"
MAILTO = os.environ.get("MMCOE_MAILTO", "yashbhure2024.comp@mmcoe.edu.in")  # Crossref polite pool
MMCOE_ALIASES = ["mmcoe", "marathwadamitramandal", "mmcollegeofengineering"]  # letters only, lower case
DELAY_SEC = 6          # between Vidwan profiles - be polite to the site
OUT = Path("vidwan_output")
TITLES = {"dr", "mrs", "ms", "mr", "prof", "professor", "er", "smt", "shri", "miss", "sir", "madam"}

MAIN_SHEET = "combined-central format 26-27"
SCHEMA = ["Sr. No.", "Name of Department", "Name of Faculty", "Author(s)", "Journal/\n conference",
          "National/\n International", "Name of Journal/ Conference", "Title of paper",
          "Volume & Issue number, Page number", "Month and Year of Paper Publication",
          "URL of Journal/Conference", "URL of the research paper", "ISSN/ISBN Number",
          "Q1/Q2/Q3/Q4", "Impact Factor", "Is Journal/conference Indexed",
          "Cite this ( plain Text)", "Number of Citations received till date"]
C = {n: i for i, n in enumerate(SCHEMA)}   # column index by name
REVIEW_EXTRA = ["Why it needs review", "Vidwan ID", "Name match", "Matched author (as printed)",
                "Crossref title match %", "DOI found", "Where the data came from"]
EVIDENCE_COLS = ["Sr. No.", "Name of Faculty", "Title of paper", "Vidwan ID", "DOI", "Name match",
                 "Matched author (as printed)", "Corroboration", "Crossref title match %",
                 "Author list from", "First seen"]
SUMMARY_COLS = ["Sr. No.", "Name of Faculty", "Department", "Vidwan ID", "ORCID", "Profile identity check",
                "Papers Vidwan says it lists", "Papers captured", "Accepted", "Needs review",
                "Completeness", "Capture method (json / page / text)"]

S = requests.Session()
S.headers["User-Agent"] = f"MMCOE-Publications-Agent/2.0 (mailto:{MAILTO})"

# =============================================================================================
# 1. NAMES  (handles First Last, Last First, "Last, First", initials, run-together initials, ...)
# =============================================================================================
def clean(s):
    return re.sub(r"\s+", " ", str(s if s is not None else "")).strip()

def deaccent(s):
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))

def words(s):
    """lower-case ascii words; dots, hyphens, digits, quotes become separators: 'K.S.' -> k s"""
    s = deaccent(str(s)).replace("'", "").replace("’", "")
    return re.sub(r"[^A-Za-z]+", " ", s).lower().split()

def alpha(s):
    return re.sub(r"[^a-z]", "", deaccent(str(s)).lower())

def norm_title(s):
    s = htmllib.unescape(re.sub(r"<[^>]+>", " ", str(s)))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", deaccent(s).lower())).strip()

def same_word(a, b):
    return a == b or (len(a) >= 5 and len(b) >= 5 and fuzz.ratio(a, b) >= 90)

class Person:
    """A faculty name as written in the CSV, e.g. 'Dr. Ms. Kalpana Sunil Thakre'."""
    def __init__(self, full):
        toks = [t for t in words(full) if t not in TITLES]
        self.full = clean(full)
        if len(toks) >= 2:
            self.given, self.middle, self.family = toks[0], toks[1:-1], toks[-1]
        else:
            self.given, self.middle, self.family = "", [], (toks[0] if toks else "")

def author_readings(raw):
    """All sensible (given_words, family_words) readings of one author string."""
    raw = clean(raw)
    if not raw:
        return []
    if raw.count(",") == 1:
        fam, giv = (x.strip() for x in raw.split(","))
        f = [w for w in words(fam) if w not in TITLES]
        g = [w for w in words(giv) if w not in TITLES]
        if f and g:
            return [(g, f)]
    t = [w for w in words(raw) if w not in TITLES]
    if not t:
        return []
    if len(t) == 1:
        return [([], t)]
    return [(t[:-1], [t[-1]]),      # First Middle Last  /  K S Thakre
            (t[1:], [t[0]])]        # Last First Middle  /  Thakre Kalpana  /  Thakre KS

def family_match(fam_words, fac_family):
    if not fam_words or not fac_family:
        return None
    cands = {fam_words[-1], "".join(fam_words)}
    if fac_family in cands:
        return "exact"
    if len(fac_family) >= 5 and any(len(c) >= 5 and fuzz.ratio(c, fac_family) >= 88 for c in cands):
        return "fuzzy"
    return None

def given_quality(a_given, p):
    """('full'|'initials'|'weak'|'conflict'|None, detail)"""
    if not a_given or not p.given:
        return None, "no given name"
    seq = [p.given] + p.middle
    ini = "".join(w[0] for w in seq)
    first, rest = a_given[0], a_given[1:]
    full, matched = False, 0
    if len(first) == 1:
        if first != p.given[0]:
            return None, "first initial differs"
        matched = 1
    elif same_word(first, p.given):
        full, matched = True, 1
    elif len(first) <= 3 and ini.startswith(first):      # run-together initials 'ks'
        matched = len(first)
    else:
        return None, "first name differs"
    mids = {w[0] for w in p.middle}
    for m in rest:
        if len(m) == 1:
            ok = m in mids
        else:
            ok = any(m[0] == w[0] and fuzz.ratio(m, w) >= 70 for w in p.middle)
        if not ok:
            return "conflict", f"'{m}' does not fit the faculty's middle name"
        matched += 1
    if full:
        return "full", "full first name"
    return ("initials", "first + middle initials") if matched >= 2 else ("weak", "single initial only")

RANK = {"full": 3, "initials": 2, "weak": 1}

def match_person(readings, persons):
    """Best match of one author (its readings) against a faculty (list of Person variants)."""
    best, best_detail, conflict = None, "", ""
    for p in persons:
        for g, f in readings:
            fk = family_match(f, p.family)
            if not fk:
                continue
            q, d = given_quality(g, p)
            if q == "conflict":
                conflict = d
                continue
            if q is None:
                continue
            if fk == "fuzzy":
                q, d = ("initials" if q == "full" else "weak"), d + "; surname spelt differently"
            if best is None or RANK[q] > RANK[best]:
                best, best_detail = q, d
    return best, best_detail, conflict

def norm_orcid(s):
    m = re.search(r"\d{4}-\d{4}-\d{4}-\d{3}[\dXx]", str(s or ""))
    return m.group(0).upper() if m else ""

def orcid_checksum_ok(o):
    d = o.replace("-", "")
    if len(d) != 16:
        return False
    total = 0
    for ch in d[:-1]:
        total = (total + int(ch)) * 2
    check = (12 - total % 11) % 11
    return d[-1] == ("X" if check == 10 else str(check))

def norm_doi(s):
    s = unquote(str(s or "")).strip().lower()
    s = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", "", s)
    return s.rstrip(".,;)]}>\"'")

DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"'<>]+", re.I)
def find_doi(*texts):
    for t in texts:
        m = DOI_RE.search(unquote(str(t or "")))
        if m:
            return norm_doi(m.group(0))
    return ""

def mentions_mmcoe(text):
    a = alpha(text)
    return any(x in a for x in MMCOE_ALIASES)

# =============================================================================================
# 2. FACULTY CSV
# =============================================================================================
HEADER_MAP = {
    "name": ("name_of_faculty", "faculty_name", "name"),
    "vidwan": ("vidwan_id", "vidhwan_id", "vidwan"),
    "orcid": ("orcid_id", "orcid", "orsid", "orsid_id"),
    "scopus": ("scopus_id", "scopus_author_id", "scopus"),
    "wos": ("web_of_science_id", "wos_id", "researcher_id", "researcherid"),
    "dept": ("department", "name_of_department", "dept"),
    "variants": ("name_variants", "also_known_as", "aliases"),
}

def digits_only(s):
    s = clean(s)
    return re.sub(r"\.0+$", "", s)       # Excel turns 416635 into 416635.0

def load_faculty(path, default_dept=""):
    with open(path, encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    out, warnings = [], []
    for r in rows:
        low = {re.sub(r"[^a-z0-9]+", "_", k.strip().lower()).strip("_"): (v or "") for k, v in r.items() if k}
        def pick(key):
            for h in HEADER_MAP[key]:
                if h in low:
                    return clean(low[h])
            return ""
        name = pick("name")
        if not name:
            continue
        orcid_raw = pick("orcid")
        orcid = norm_orcid(orcid_raw)
        if orcid_raw and not orcid:
            warnings.append(f"{name}: ORCID '{orcid_raw}' is not in the 0000-0000-0000-0000 format; ignored")
        elif orcid and not orcid_checksum_ok(orcid):
            warnings.append(f"{name}: ORCID {orcid} fails the ORCID check digit - please re-check it")
        variants = [clean(v) for v in re.split(r"[;|]", pick("variants")) if clean(v)]
        out.append({
            "faculty_name": name, "vidwan_id": digits_only(pick("vidwan")), "orcid": orcid,
            "scopus": digits_only(pick("scopus")), "wos": pick("wos"),
            "department": pick("dept") or default_dept,
            "persons": [Person(name)] + [Person(v) for v in variants],
        })
    return out, warnings

# =============================================================================================
# 3. VIDWAN PAGE CAPTURE  (browser) + turning what it saw into paper candidates
# =============================================================================================
EXPAND_LABELS = ["Journal Articles", "Journal Article", "Conference Proceedings", "Books", "Book Chapters",
                 "Show More", "Load More", "View More", "View All", "Read More", "See More", "Next"]
NOISE_SECTIONS = ("project", "patent", "honour", "honor", "award", "member", "qualif", "experience",
                  "expertise", "personal", "contact", "citation", "h-index", "score")
EXCL_KEYS = ("fund", "agency", "grant", "sanction", "honour", "honor", "award", "qualif", "degree",
             "designation", "experience", "membership", "patent")

HARVEST_JS = r"""
() => {
  const out = [], seen = new Set();
  const sel = 'li, tr, article, .card, .list-group-item, [class*="publication"], [class*="pub-"], [class*="paper"]';
  for (const n of document.querySelectorAll(sel)) {
    if (n.querySelector('li, tr, article, .card, .list-group-item')) continue;
    const t = (n.innerText || '').replace(/\s+/g, ' ').trim();
    if (t.length < 25 || t.length > 1500 || seen.has(t)) continue;
    seen.add(t);
    let sec = '', p = n;
    while (p && !sec) {
      let s = p.previousElementSibling;
      while (s && !sec) {
        if (/^H[1-6]$/.test(s.tagName) || s.matches('legend,[class*="title"],[class*="heading"]'))
          sec = (s.innerText || '').trim().slice(0, 80);
        s = s.previousElementSibling;
      }
      p = p.parentElement;
    }
    out.push({text: t, hrefs: [...n.querySelectorAll('a[href]')].map(a => a.href), section: sec});
  }
  return out;
}
"""

class VidwanBrowser:
    """Opens one Vidwan profile, expands every tab / 'show more' / next page and records everything."""
    def __init__(self, headed=False, dump_dir=None):
        self.headed, self.dump_dir = headed, (Path(dump_dir) if dump_dir else None)

    def __enter__(self):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        self.browser = self._pw.chromium.launch(headless=not self.headed)
        self.page = self.browser.new_page()
        return self

    def __exit__(self, *a):
        try:
            self.browser.close()
        finally:
            self._pw.stop()

    def _harvest(self, store):
        try:
            for it in self.page.evaluate(HARVEST_JS):
                store.setdefault(it["text"], it)
        except Exception:
            pass

    def fetch(self, vid):
        page, captured, store = self.page, [], {}
        def on_response(resp):
            try:
                if "json" in resp.headers.get("content-type", "") and "inflibnet" in resp.url:
                    captured.append({"url": resp.url, "data": resp.json()})
            except Exception:
                pass
        page.on("response", on_response)
        try:
            resp = page.goto(PROFILE_URL.format(vid), wait_until="domcontentloaded", timeout=60000)
            if resp is not None and resp.status >= 400:
                raise RuntimeError(f"Vidwan returned HTTP {resp.status} for profile {vid}")
            try:
                page.wait_for_load_state("networkidle", timeout=20000)
            except Exception:
                pass
            base_url = page.url
            self._harvest(store)
            for _ in range(4):                                   # infinite-scroll pages
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                page.wait_for_timeout(700)
                self._harvest(store)
            tabs = ("Journal Articles", "Journal Article", "Conference Proceedings", "Books", "Book Chapters")
            for label in EXPAND_LABELS:
                pat = re.compile(rf"^\s*{re.escape(label)}\s*$", re.I)
                for _ in range(60):
                    before = len(store)
                    try:
                        loc = page.get_by_text(pat).first
                        if not loc.is_visible():
                            break
                        loc.click(timeout=3000)
                        page.wait_for_timeout(900)
                    except Exception:
                        break
                    if page.url != base_url:                     # a link took us away: come back, stop using it
                        page.go_back(wait_until="domcontentloaded")
                        break
                    self._harvest(store)
                    if label in tabs or len(store) == before:    # tabs are clicked once; "more"/"next" until nothing new
                        break
            text = page.inner_text("body")
            html = page.content()
        finally:
            page.remove_listener("response", on_response)
        if self.dump_dir:                                        # opt-in debugging only
            self.dump_dir.mkdir(parents=True, exist_ok=True)
            (self.dump_dir / f"{vid}.html").write_text(html, encoding="utf-8")
            (self.dump_dir / f"{vid}.txt").write_text(text, encoding="utf-8")
            (self.dump_dir / f"{vid}_network.json").write_text(json.dumps(captured, indent=1, default=str), encoding="utf-8")
        m = re.search(r"Publications\s*\(\s*(\d+)\s*\)", text)
        return {"text": text, "captured": captured, "dom_items": list(store.values()),
                "declared": int(m.group(1)) if m else None}

ALIASES = {
    "authors": ("authors", "author", "author_names", "authornames", "coauthors", "author_list"),
    "journal": ("journal", "journal_name", "journalname", "source", "source_title", "publication_name",
                "venue", "conference", "conference_name", "booktitle", "book_title", "published_in"),
    "year": ("year", "pub_year", "publication_year", "published_year", "publicationyear", "pubyear"),
    "date": ("date", "publication_date", "published_date", "pub_date"),
    "volume": ("volume", "vol"), "issue": ("issue", "issue_no", "number"),
    "pages": ("pages", "page", "page_no", "pagenumber", "page_numbers", "pp"),
    "issn": ("issn", "isbn", "issn_isbn"), "doi": ("doi",),
    "url": ("url", "link", "pdf", "paper_url", "publication_url"),
    "category": ("type", "publication_type", "category", "pub_type", "document_type", "kind"),
}
TITLE_KEYS = ("title", "publication_title", "paper_title", "articletitle", "article_title", "pub_title",
              "publicationtitle")

def walk(o):
    if isinstance(o, dict):
        yield o
        for v in o.values():
            yield from walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from walk(v)

def as_text(v):
    if isinstance(v, (list, tuple)):
        return ", ".join(as_text(x) for x in v if x)
    if isinstance(v, dict):
        return clean(v.get("name") or v.get("title") or "")
    return clean(v)

def guess_title(raw):
    """Best guess of the title inside a citation line (only used when Crossref has nothing)."""
    m = re.search(r"[\"“](.{15,}?)[\"”]", raw)
    if m:
        return clean(m.group(1)).rstrip(",.")
    parts = [p.strip() for p in re.split(r"\.\s+|\?\s+", raw) if len(p.strip()) >= 20]
    return max(parts, key=len) if parts else raw

def make_cand(src, **kw):
    c = {"src": src, "title": "", "raw": "", "doi": "", "url": "", "authors": "", "journal": "", "year": "",
         "volume": "", "issue": "", "pages": "", "issn": "", "category": "", "date": ""}
    c.update({k: v for k, v in kw.items() if v})
    return c

def cands_from_json(captured):
    out = []
    for cap in captured:
        for d in walk(cap["data"]):
            lk = {str(k).lower(): v for k, v in d.items()}
            if any(any(x in k for x in EXCL_KEYS) for k in lk):
                continue
            t = next((as_text(lk[k]) for k in TITLE_KEYS if isinstance(lk.get(k), str) and len(lk[k]) >= 20), "")
            if not t:
                continue
            f = {name: next((as_text(lk[a]) for a in al if lk.get(a) not in (None, "", [])), "")
                 for name, al in ALIASES.items()}
            if re.search(r"project|patent", f["category"], re.I):
                continue
            f["doi"] = find_doi(f["doi"], f["url"], json.dumps(d))
            out.append(make_cand("vidwan-json", title=t, raw=t, **{k: v for k, v in f.items() if k != "doi"},
                                 doi=f["doi"]))
    return out

def cands_from_dom(items):
    out = []
    for it in items:
        sec = (it.get("section") or "").lower()
        if any(x in sec for x in NOISE_SECTIONS):
            continue
        text = clean(it["text"])
        if len(text.split()) < 5 or not (re.search(r"\b(19|20)\d{2}\b", text) or it.get("hrefs") or "," in text):
            continue
        doi = find_doi(*(it.get("hrefs") or []), text)
        cat = "Conference" if re.search(r"conference|proceeding", sec, re.I) else (
              "Book" if re.search(r"book", sec, re.I) else "")
        out.append(make_cand("vidwan-page", title=guess_title(text), raw=text, doi=doi, category=cat))
    return out

STOP_HEAD = re.compile(r"^(patents?|honou?rs?|awards?|memberships?|research projects?|projects?|qualification|"
                       r"experience|expertise)\b", re.I)
def cands_from_text(text):
    _, _, tail = text.partition("Publications (")
    out, cat = [], ""
    for line in tail.splitlines()[1:]:
        line = clean(line)
        if not line:
            continue
        if len(line) < 40 and STOP_HEAD.match(line):
            break
        if len(line) < 40:
            cat = "Conference" if re.search(r"conference|proceeding", line, re.I) else (
                  "Book" if re.search(r"^books?|chapter", line, re.I) else cat)
            continue
        if 30 <= len(line) <= 700 and len(line.split()) >= 5 and not line.lower().startswith(("funding", "read more")):
            out.append(make_cand("vidwan-text", title=guess_title(line), raw=line, doi=find_doi(line), category=cat))
    return out

def cand_key(c):
    return c["doi"] if c["doi"] else hashlib.sha1(norm_title(c["raw"] or c["title"])[:200].encode()).hexdigest()

def dedupe(cands):
    seen, out = set(), []
    for c in cands:
        k = cand_key(c)
        if k not in seen:
            seen.add(k)
            out.append(c)
    return out

def collect_candidates(profile):
    """Use every capture method, keep the one closest to the number Vidwan says it lists."""
    res = {"json": dedupe(cands_from_json(profile["captured"])),
           "page": dedupe(cands_from_dom(profile["dom_items"])),
           "text": dedupe(cands_from_text(profile["text"]))}
    decl, order = profile.get("declared"), ["json", "page", "text"]
    nonempty = [k for k in order if res[k]]
    if not nonempty:
        return "none", [], res
    if decl is None:
        pick = nonempty[0]
    else:
        pick = min(nonempty, key=lambda k: (abs(len(res[k]) - decl), order.index(k)))
    return pick, res[pick], res

# =============================================================================================
# 4. PROFILE IDENTITY
# =============================================================================================
def check_profile(fac, text):
    lines = [clean(l) for l in text.splitlines() if 3 < len(clean(l)) < 80][:120]
    name_ok = False
    for l in lines:
        r = author_readings(l)
        q, _, _ = match_person(r, fac["persons"])
        if q in ("full", "initials"):
            name_ok = True
            break
    aff = mentions_mmcoe(text)
    found = {norm_orcid(m) for m in re.findall(r"\d{4}-\d{4}-\d{4}-\d{3}[\dXx]", text)}
    orcid_ok = bool(fac["orcid"]) and fac["orcid"] in found
    orcid_bad = bool(fac["orcid"]) and bool(found) and fac["orcid"] not in found
    scopus_ok = bool(fac["scopus"]) and fac["scopus"] in text
    wos_ok = bool(fac["wos"]) and fac["wos"] in text
    ids_ok = orcid_ok or scopus_ok or wos_ok
    if orcid_bad:
        return False, f"MISMATCH: page shows ORCID {sorted(found)}, CSV has {fac['orcid']}"
    if name_ok and (aff or ids_ok):
        return True, "Verified"
    return False, (f"Review: name {'matches' if name_ok else 'NOT found'}, MMCOE {'yes' if aff else 'no'}, "
                   f"ids {'yes' if ids_ok else 'no'}")

# =============================================================================================
# 5. CROSSREF + ORCID
# =============================================================================================
class Crossref:
    def __init__(self, mailto=MAILTO, delay=0.25):
        self.mailto, self.delay, self.cache = mailto, delay, {}

    def _get(self, url, params=None):
        for attempt in range(3):
            try:
                r = S.get(url, params=params, timeout=25)
                if r.status_code == 200:
                    return r.json()
                if r.status_code == 404:
                    return None
                if r.status_code in (429, 500, 502, 503, 504):
                    time.sleep(2 * (attempt + 1))
                    continue
                return None
            except Exception:
                time.sleep(2 * (attempt + 1))
            finally:
                time.sleep(self.delay)
        return None

    def by_doi(self, doi):
        k = "doi:" + doi
        if k not in self.cache:
            j = self._get(f"{CROSSREF}/{doi}", {"mailto": self.mailto})
            self.cache[k] = (j or {}).get("message")
        return self.cache[k]

    def search(self, query):
        k = "q:" + norm_title(query)[:200]
        if k not in self.cache:
            j = self._get(CROSSREF, {"query.bibliographic": query[:400], "rows": 5, "mailto": self.mailto})
            self.cache[k] = ((j or {}).get("message") or {}).get("items") or []
        return self.cache[k]

def cr_title(cr):
    return clean(htmllib.unescape(re.sub(r"<[^>]+>", " ", (cr.get("title") or [""])[0])))

def cr_year(cr):
    for key in ("issued", "published-print", "published-online", "published"):
        dp = (cr.get(key, {}).get("date-parts") or [[None]])[0]
        if dp and dp[0]:
            return dp[0]
    return None

def title_score(cr, cand):
    t = norm_title(cr_title(cr))
    if len(t) < 12:
        return 0
    if cand["src"] == "vidwan-json":
        return fuzz.token_sort_ratio(t, norm_title(cand["title"]))
    return fuzz.partial_ratio(t, norm_title(cand["raw"])) if len(t) >= 15 else 0

def crossref_match(xr, cand):
    """(message, score, note). A DOI given by Vidwan must also agree with the title."""
    note = ""
    if cand["doi"]:
        cr = xr.by_doi(cand["doi"])
        if cr:
            sc = title_score(cr, cand)
            if sc >= (70 if cand["src"] == "vidwan-json" else 85):
                return cr, max(sc, 90), note
            note = f"DOI {cand['doi']} on the Vidwan page does not match the paper title; searched by title instead"
    best, best_sc = None, 0
    for it in xr.search(cand["title"] if cand["src"] == "vidwan-json" else cand["raw"]):
        sc = title_score(it, cand)
        y, vy = cr_year(it), re.search(r"\b(19|20)\d{2}\b", cand.get("year", "") or "")
        if y and vy and abs(y - int(vy.group(0))) > 1:
            continue
        if sc > best_sc:
            best, best_sc = it, sc
    if best and best_sc >= 93:
        return best, best_sc, note
    return None, 0, note

class OrcidWorks:
    def __init__(self):
        self.cache = {}

    def get(self, orcid):
        if not orcid:
            return None
        if orcid not in self.cache:
            data = None
            try:
                r = S.get(ORCID_WORKS.format(orcid), headers={"Accept": "application/json"}, timeout=25)
                if r.status_code == 200:
                    data = r.json()
            except Exception:
                data = None
            if data is None:
                self.cache[orcid] = None
            else:
                dois, titles = set(), []
                for g in data.get("group", []):
                    for e in (g.get("external-ids") or {}).get("external-id", []):
                        if str(e.get("external-id-type", "")).lower() == "doi":
                            dois.add(norm_doi(e.get("external-id-value")))
                    for ws in g.get("work-summary", []):
                        v = (((ws.get("title") or {}).get("title")) or {}).get("value")
                        if v:
                            titles.append(norm_title(v))
                self.cache[orcid] = {"dois": dois, "titles": titles}
            time.sleep(0.3)
        return self.cache[orcid]

# =============================================================================================
# 6. DECIDE: is this paper really by THIS faculty?
# =============================================================================================
def authors_from_crossref(cr):
    out = []
    for a in cr.get("author", []) or []:
        fam, giv = clean(a.get("family")), clean(a.get("given"))
        if fam or giv:
            raw = clean(f"{giv} {fam}")
            readings = [(words(giv), words(fam)), (words(fam), words(giv))] if giv and fam else author_readings(raw)
        else:
            raw = clean(a.get("name"))
            readings = author_readings(raw)
        out.append({"raw": raw, "readings": [r for r in readings if r[0] or r[1]],
                    "orcid": norm_orcid(a.get("ORCID")),
                    "affils": [clean(x.get("name")) for x in a.get("affiliation", []) or []]})
    return out

def assess(fac, cand, cr, score, others, orcid_works, profile_ok, profile_msg, xr_note=""):
    reasons, info = [], {"quality": "", "detail": "", "matched": "", "corr": [], "author_src": ""}
    if xr_note:
        reasons.append(xr_note)
    if not profile_ok:
        reasons.append(f"Vidwan profile identity not verified ({profile_msg})")
    if cr is None:
        reasons.append("Paper not found in Crossref, so authorship could not be checked independently")
        info["author_src"] = "Vidwan only" if cand["authors"] else "none"
        return reasons, info
    if cr.get("type") == "posted-content":
        reasons.append("Crossref lists this as a preprint, not a published paper")
    authors = authors_from_crossref(cr)
    info["author_src"] = "Crossref"
    if not authors:
        reasons.append("Crossref has no author list for this paper")
        return reasons, info
    hits, conflicts = [], []
    for i, a in enumerate(authors):
        q, d, conf = match_person(a["readings"], fac["persons"])
        if q:
            hits.append((i, q, d))
        elif conf:
            conflicts.append(f"{a['raw']}: {conf}")
    if not hits:
        reasons.append("Faculty name not found in the author list" +
                       (f" (same surname but different initials: {'; '.join(conflicts)})" if conflicts else ""))
        return reasons, info
    hits.sort(key=lambda h: -RANK[h[1]])
    i, q, d = hits[0]
    a = authors[i]
    info.update(quality=q, detail=d, matched=a["raw"])
    orc_doi = bool(orcid_works) and (
        any(norm_doi(cr.get("DOI")) == x for x in orcid_works["dois"]) or
        any(fuzz.ratio(norm_title(cr_title(cr)), t) >= 95 for t in orcid_works["titles"]))
    orc_author = bool(fac["orcid"]) and a["orcid"] == fac["orcid"]
    orc_clash = bool(fac["orcid"]) and bool(a["orcid"]) and a["orcid"] != fac["orcid"]
    affil = any(mentions_mmcoe(x) for x in a["affils"])
    affil_other = bool(a["affils"]) and not affil
    co = []
    for o in others:
        for j, b in enumerate(authors):
            if j != i and match_person(b["readings"], o["persons"])[0] in ("full", "initials"):
                co.append(o["faculty_name"])
                break
    info["corr"] = [x for x, f in (("paper is in the faculty's ORCID record", orc_doi),
                                   ("author ORCID matches", orc_author), ("MMCOE affiliation on the paper", affil),
                                   ("MMCOE co-author(s): " + ", ".join(co[:3]), bool(co))) if f]
    strong = orc_doi or orc_author
    if orc_clash:
        reasons.append(f"The matched author has a different ORCID ({a['orcid']}) - likely another person")
    if len(hits) > 1 and not strong:
        reasons.append("More than one author fits the name: " + ", ".join(authors[h[0]]["raw"] for h in hits))
    if q == "initials" and not (strong or affil or co):
        reasons.append(f"Only initials match ('{a['raw']}') and nothing else confirms it is our faculty")
    if q == "weak" and not (strong or affil):
        reasons.append(f"Weak name match ('{a['raw']}': {d}) and no ORCID / MMCOE affiliation to confirm it")
    if affil_other and not strong:
        reasons.append("Crossref gives this author a different institution: " + "; ".join(a["affils"][:2]))
    return reasons, info

# =============================================================================================
# 7. BUILD THE EXCEL ROW
# =============================================================================================
TYPE_MAP = {"journal-article": "Journal", "proceedings-article": "Conference", "book-chapter": "Book Chapter",
            "book": "Book", "monograph": "Book", "edited-book": "Book", "reference-entry": "Book Chapter"}
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
IEEE_MONTHS = ["Jan.", "Feb.", "Mar.", "Apr.", "May", "Jun.", "Jul.", "Aug.", "Sep.", "Oct.", "Nov.", "Dec."]

def cr_date(cr):
    for key in ("issued", "published-print", "published-online", "published"):
        dp = (cr.get(key, {}).get("date-parts") or [[None]])[0]
        if dp and dp[0]:
            return dp[0], (dp[1] if len(dp) > 1 else None), (dp[2] if len(dp) > 2 else None)
    return None

def initials_of(given):
    out = []
    for w in re.findall(r"[^\W\d_]+", given or ""):
        out.extend(list(w) if (w.isupper() and len(w) <= 3) else [w[0]])
    return " ".join(c.upper() + "." for c in out)

def ieee(cr):
    names = [clean(f"{initials_of(a.get('given'))} {a.get('family', '') or a.get('name', '')}") for a in cr.get("author", []) or []]
    if not names:
        a = ""
    elif len(names) > 6:
        a = names[0] + " et al."
    elif len(names) == 1:
        a = names[0]
    elif len(names) == 2:
        a = f"{names[0]} and {names[1]}"
    else:
        a = ", ".join(names[:-1]) + ", and " + names[-1]
    venue = (cr.get("container-title") or [""])[0]
    head = f'{a}, "{cr_title(cr)},"' if a else f'"{cr_title(cr)},"'
    parts = [venue]
    if cr.get("volume"): parts.append(f"vol. {cr['volume']}")
    if cr.get("issue"): parts.append(f"no. {cr['issue']}")
    if cr.get("page"): parts.append(f"pp. {cr['page']}")
    d = cr_date(cr)
    if d:
        parts.append((f"{IEEE_MONTHS[d[1] - 1]} " if d[1] and 1 <= d[1] <= 12 else "") + str(d[0]))
    if cr.get("DOI"): parts.append(f"doi: {cr['DOI']}")
    return head + " " + ", ".join(p for p in parts if p) + "."

def national_intl(venue):
    v = venue.lower()
    if "international" in v or "intl" in v:
        return "International"
    if "national" in v:
        return "National"
    return ""

def build_row(fac, cand, cr, today):
    row = [""] * len(SCHEMA)
    def put(name, val):
        row[C[name]] = "" if val is None else val
    put("Name of Department", fac["department"])
    put("Name of Faculty", fac["faculty_name"])
    if cr:
        d = cr_date(cr)
        venue = ((cr.get("event") or {}).get("name") if cr.get("type") == "proceedings-article" and
                 (cr.get("event") or {}).get("name") else "") or (cr.get("container-title") or [""])[0]
        vip = ", ".join(x for x in (f"Volume {cr['volume']}" if cr.get("volume") else "",
                                    f"Issue {cr['issue']}" if cr.get("issue") else "",
                                    f"pp. {cr['page']}" if cr.get("page") else "") if x)
        put("Author(s)", ", ".join(clean(f"{a.get('given', '')} {a.get('family', '') or a.get('name', '')}")
                                   for a in cr.get("author", []) or []))
        put("Journal/\n conference", TYPE_MAP.get(cr.get("type"), cand["category"] or cr.get("type", "")))
        put("Name of Journal/ Conference", clean(venue))
        put("Title of paper", cr_title(cr))
        put("Volume & Issue number, Page number", vip)
        if d:
            put("Month and Year of Paper Publication",
                f"{MONTHS[d[1] - 1]} {d[0]}" if d[1] and 1 <= d[1] <= 12 else str(d[0]))
        put("URL of the research paper", f"https://doi.org/{cr['DOI']}" if cr.get("DOI") else "")
        put("ISSN/ISBN Number", ", ".join(cr.get("ISSN") or cr.get("ISBN") or []))
        put("Cite this ( plain Text)", ieee(cr))
        put("Number of Citations received till date", cr.get("is-referenced-by-count", ""))
        put("National/\n International", national_intl(clean(venue)))
    else:                                    # keep whatever Vidwan told us, so no paper is lost
        put("Author(s)", cand["authors"])
        put("Journal/\n conference", cand["category"] or "")
        put("Name of Journal/ Conference", cand["journal"])
        put("Title of paper", cand["title"])
        put("Volume & Issue number, Page number",
            ", ".join(x for x in (f"Volume {cand['volume']}" if cand["volume"] else "",
                                  f"Issue {cand['issue']}" if cand["issue"] else "",
                                  f"pp. {cand['pages']}" if cand["pages"] else "") if x))
        put("Month and Year of Paper Publication", cand["date"] or cand["year"])
        put("URL of the research paper", cand["url"] or (f"https://doi.org/{cand['doi']}" if cand["doi"] else ""))
        put("ISSN/ISBN Number", cand["issn"])
        put("National/\n International", national_intl(cand["journal"]))
    return row

# =============================================================================================
# 8. STATE + EXCEL OUTPUT
# =============================================================================================
def open_state(out):
    out.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(out / "state.db")
    db.execute("CREATE TABLE IF NOT EXISTS seen (vidwan_id TEXT, k TEXT, first_seen TEXT, PRIMARY KEY (vidwan_id, k))")
    return db

def first_seen(db, vid, k):
    db.execute("INSERT OR IGNORE INTO seen VALUES (?, ?, ?)", (vid, k, dt.date.today().isoformat()))
    return db.execute("SELECT first_seen FROM seen WHERE vidwan_id=? AND k=?", (vid, k)).fetchone()[0]

HEAD_FILL = PatternFill("solid", fgColor="F4CCCC")
REVIEW_FILL = PatternFill("solid", fgColor="FFF2CC")
THIN = Side(style="thin")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
BAD_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

def set_cell(ws, r, c, v, font, fill=None, align=None):
    if isinstance(v, str):
        v = BAD_CHARS.sub("", v)
    cell = ws.cell(r, c, v)
    if isinstance(v, str) and v.startswith("="):
        cell.data_type = "s"                       # scraped text must never run as an Excel formula
    cell.font, cell.border = font, BORDER
    cell.alignment = align or Alignment(wrap_text=True, vertical="center")
    if fill:
        cell.fill = fill
    return cell

def write_sheet(wb, title, headers, rows, widths=None, first=False, review_from=None):
    ws = wb.active if first else wb.create_sheet()
    ws.title = title[:31]
    hf, bf = Font(name="Cambria", size=12, bold=True), Font(name="Cambria", size=12)
    ctr = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for j, h in enumerate(headers, 1):
        set_cell(ws, 1, j, h, hf, HEAD_FILL, ctr)
    for i, r in enumerate(rows, 2):
        for j, v in enumerate(r, 1):
            set_cell(ws, i, j, v, bf, None, ctr if (j == 1 or (headers[j - 1] in (
                "Sr. No.", "Month and Year of Paper Publication", "Number of Citations received till date"))) else None)
    for j in range(1, len(headers) + 1):
        ws.column_dimensions[get_column_letter(j)].width = (widths or {}).get(headers[j - 1], 22)
    ws.freeze_panes = "D2" if title in (MAIN_SHEET, "Needs Review") else "A2"
    ws.row_dimensions[1].height = 45
    return ws

MAIN_WIDTHS = {"Sr. No.": 6, "Name of Department": 16, "Name of Faculty": 22, "Author(s)": 34,
               "Journal/\n conference": 12, "National/\n International": 13, "Name of Journal/ Conference": 28,
               "Title of paper": 40, "Volume & Issue number, Page number": 20, "Month and Year of Paper Publication": 14,
               "URL of Journal/Conference": 18, "URL of the research paper": 30, "ISSN/ISBN Number": 14,
               "Q1/Q2/Q3/Q4": 9, "Impact Factor": 9, "Is Journal/conference Indexed": 16,
               "Cite this ( plain Text)": 55, "Number of Citations received till date": 12,
               "Why it needs review": 50, "Name match": 22, "Matched author (as printed)": 24, "Corroboration": 40}

def save_workbook(wb, out):
    path = out / f"vidwan_publications_{dt.date.today().isoformat()}.xlsx"
    try:
        tmp = path.with_suffix(".tmp.xlsx")
        wb.save(tmp)
        os.replace(tmp, path)
    except PermissionError:                        # file is open in Excel
        path = out / f"vidwan_publications_{dt.datetime.now().strftime('%Y-%m-%d_%H%M%S')}.xlsx"
        wb.save(path)
    return path

def write_excel(accepted, review, evidence, summary, log, out):
    wb = Workbook()
    write_sheet(wb, MAIN_SHEET, SCHEMA, [[i] + r[1:] for i, r in enumerate(accepted, 1)], MAIN_WIDTHS, first=True)
    ws = wb[MAIN_SHEET]
    ws.cell(1, C["Is Journal/conference Indexed"] + 1).value = "Is Journal/conference Indexed\n(mention as WoS/Scopus) proof"
    write_sheet(wb, "Needs Review", SCHEMA + REVIEW_EXTRA, [[i] + r[1:] for i, r in enumerate(review, 1)], MAIN_WIDTHS)
    for row in wb["Needs Review"].iter_rows(min_row=2):
        for c in row:
            c.fill = REVIEW_FILL
    write_sheet(wb, "Accepted Evidence", EVIDENCE_COLS, [[i] + r for i, r in enumerate(evidence, 1)], MAIN_WIDTHS)
    write_sheet(wb, "Faculty Summary", SUMMARY_COLS, [[i] + r for i, r in enumerate(summary, 1)], {"Name of Faculty": 30,
                "Profile identity check": 45, "Completeness": 50, "Capture method (json / page / text)": 24})
    write_sheet(wb, "Run Log", ["Time", "Faculty", "Vidwan ID", "Event"], log, {"Time": 18, "Faculty": 30, "Event": 110})
    return save_workbook(wb, out)

# =============================================================================================
# 9. THE RUN
# =============================================================================================
def process_faculty(fac, profile, xr, orc, others, db, since):
    ok, msg = check_profile(fac, profile["text"])
    method, cands, allres = collect_candidates(profile)
    acc, rev, evd = [], [], []
    works = orc.get(fac["orcid"]) if orc else None
    today = dt.date.today()
    for cand in cands:
        cr, score, note = crossref_match(xr, cand)
        reasons, info = assess(fac, cand, cr, score, others, works, ok, msg, note)
        row = build_row(fac, cand, cr, today)
        d = cr_date(cr) if cr else None
        if since and d and dt.date(d[0], d[1] or 1, d[2] or 1) < since:
            continue
        doi = (cr or {}).get("DOI") or cand["doi"]
        seen = first_seen(db, fac["vidwan_id"], norm_doi(doi) if doi else cand_key(cand))
        name_match = f"{info['quality']} ({info['detail']})" if info["quality"] else ""
        if reasons:
            rev.append(row + ["; ".join(reasons), fac["vidwan_id"], name_match, info["matched"],
                              score or "", doi, cand["src"] + (" + Crossref" if cr else "")])
        else:
            acc.append(row)
            evd.append([fac["faculty_name"], row[C["Title of paper"]], fac["vidwan_id"], doi, name_match,
                        info["matched"], "; ".join(info["corr"]) or "none needed (full name match)",
                        score, info["author_src"], seen])
    decl = profile.get("declared")
    n = len(cands)
    if not cands:
        comp = "CHECK: no publications captured" + (f" (Vidwan says {decl})" if decl else "")
    elif decl is not None and n < decl:
        comp = f"CHECK: captured {n} of {decl} - some may be missing"
    elif decl is not None and n > decl:
        comp = f"CHECK: captured {n}, Vidwan says {decl} - may include non-paper items"
    else:
        comp = "OK" if decl is not None else "OK (Vidwan gave no total to compare)"
    summ = [fac["faculty_name"], fac["department"], fac["vidwan_id"], fac["orcid"], msg, decl if decl is not None else "",
            n, len(acc), len(rev), comp, f"{method}: {len(allres['json'])} / {len(allres['page'])} / {len(allres['text'])}"]
    return acc, rev, evd, summ, f"{n} papers captured via {method}; {len(acc)} accepted, {len(rev)} to review; profile: {msg}"
def run(args, fetcher=None, xr=None, orc=None):
    faculty, warns = load_faculty(args.faculty, args.default_dept)
    if args.only:
        o = args.only.lower()
        faculty = [f for f in faculty if o == f["vidwan_id"] or o in f["faculty_name"].lower()]
    out = Path(args.out)
    db, log = open_state(out), []
    for w in warns:
        log.append([dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "", "", "WARNING: " + w])
        print("WARNING:", w)
    if faculty and not any(f["department"] for f in faculty):
        msg = "No Department column in the CSV (and no --default-dept): 'Name of Department' will be blank"
        log.append([dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "", "", "WARNING: " + msg])
        print("WARNING:", msg)
    since = dt.date.fromisoformat(args.since) if args.since else None
    xr = xr or Crossref(args.mailto)
    orc = None if args.no_orcid else (orc or OrcidWorks())
    accepted, review, evidence, summary = [], [], [], []
    own_browser = None
    if fetcher is None:
        own_browser = VidwanBrowser(args.headed, args.debug_dump).__enter__()
        fetcher = own_browser.fetch
    try:
        for n, fac in enumerate(faculty, 1):
            now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
            vid = fac["vidwan_id"]
            if not vid:
                log.append([now, fac["faculty_name"], "", "SKIPPED: no Vidwan ID in the CSV (the agent never searches by name)"])
                summary.append([fac["faculty_name"], fac["department"], "", fac["orcid"], "No Vidwan ID", "", 0, 0, 0,
                                "SKIPPED - add the Vidwan ID to the CSV", ""])
                print(f"[{n}/{len(faculty)}] {fac['faculty_name']}: skipped (no Vidwan ID)")
                continue
            print(f"[{n}/{len(faculty)}] {fac['faculty_name']} ({vid})")
            try:
                profile = fetcher(vid)
                others = [f for f in faculty if f is not fac]
                a, r, e, s, event = process_faculty(fac, profile, xr, orc, others, db, since)
                accepted += a; review += r; evidence += e; summary.append(s)
                log.append([now, fac["faculty_name"], vid, event])
                db.commit()
            except Exception as ex:
                log.append([now, fac["faculty_name"], vid, f"ERROR: {ex}"])
                summary.append([fac["faculty_name"], fac["department"], vid, fac["orcid"], "ERROR", "", 0, 0, 0,
                                f"ERROR: {ex}", ""])
                print("  ERROR:", ex)
            if own_browser:
                time.sleep(DELAY_SEC)
    finally:
        if own_browser:
            own_browser.__exit__()
    db.close()
    path = write_excel(accepted, review, evidence, summary, log, out)
    print(f"Wrote {path}  (accepted {len(accepted)}, needs review {len(review)})")
    return path
def main():
    ap = argparse.ArgumentParser(description="Vidwan publications agent (CSV in, Excel out)")
    ap.add_argument("--faculty", default="faculty_master.csv")
    ap.add_argument("--out", default=str(OUT), help="folder for the Excel file")
    ap.add_argument("--only", help="run one faculty: Vidwan ID or part of the name (still read from the CSV)")
    ap.add_argument("--since", help="keep papers published on/after YYYY-MM-DD, e.g. 2026-07-01")
    ap.add_argument("--default-dept", default="", help="used when the CSV has no Department column")
    ap.add_argument("--mailto", default=MAILTO, help="e-mail sent to Crossref (polite pool)")
    ap.add_argument("--no-orcid", action="store_true", help="skip the ORCID cross-check")
    ap.add_argument("--headed", action="store_true", help="show the browser window")
    ap.add_argument("--debug-dump", metavar="DIR", help="ONLY for debugging: also save raw page/JSON files in DIR")
    ap.add_argument("--daily", metavar="HH:MM", help="stay running and run every day at this time")
    ap.add_argument("--weekday", type=int, choices=range(7), help="with --daily: only on this weekday (0=Mon)")
    args = ap.parse_args()
    if not args.daily:
        run(args)
        return
    hh, mm = map(int, args.daily.split(":"))
    print(f"Scheduler on: {args.daily}" + (f", weekday {args.weekday}" if args.weekday is not None else ", every day"))
    last = None
    while True:
        now = dt.datetime.now()
        if (now.hour, now.minute) == (hh, mm) and (args.weekday is None or now.weekday() == args.weekday) \
                and last != now.date():
            last = now.date()
            try:
                run(args)                      # the CSV is re-read each time, so new faculty are picked up
            except Exception as e:
                print("Run failed:", e)
        time.sleep(30)
if __name__ == "__main__":
    main()