"""
Outputs normalized files plus MMCOE central, WoS Journal and WoS Conference exports.
Important: Starter API document search is not a researcher-profile/citation-history API.
Unavailable metrics are deliberately NA; the agent never fabricates yearly citation data.
"""
import argparse, csv, json, logging, os, re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from config import settings, ROOT
from src.api.clarivate_client import ClarivateClient
from src.api.errors import ApiStop
from src.api.ledger import read_ledger, max_request_number
from src.discovery.identifier_discovery import classify_identifier
from src.exporters.csv_exporter import write_csv
from src.exporters.excel_exporter import write_workbook
from src.matching.faculty_matcher import compare_author_name
from src.validation.faculty_validation import write_validation_outputs, summarize_audit, NOT_SEARCHABLE

API_BASE, API_KEY, DB = settings.api_base, settings.api_key, settings.database
INTERVAL, MAX_REQUESTS = settings.request_interval_seconds, settings.max_requests_per_run
StopRun = ApiStop  # backward-compatible alias; the legacy duplicate client was removed
MAX_PAGES = int(os.getenv("MAX_PAGES_PER_FACULTY", "5"))
FACULTY_CSV = ROOT / os.getenv("FACULTY_CSV", "data/faculty_master.csv")
if not FACULTY_CSV.exists() and (ROOT / "data" / "faculty_master.csv").exists():
    FACULTY_CSV = ROOT / "data" / "faculty_master.csv"
OUT = ROOT / "output"
LEDGER_NAME = "clarivate_request_ledger.csv"
LOG = ROOT / "logs"
RAW = OUT / "raw_api_responses"

PROFILE_COLUMNS = [
 "faculty_name","profile_name","profile_url","verified_email","affiliation","research_interests",
 "citations","citations_all","citations_since_year","h_index_all","h_index_since_year",
 "i10_index_all","i10_index_since_year","citations_since_label","profile_status",
 "search_query_used","candidate_profiles","error","Sr_No","Scopus_ID","Web_of_Science_ID","ORCID_ID","Vidwan_ID"
]
PUBLICATION_COLUMNS = [
 "faculty_name","profile_name","profile_url","paper_title","authors","publication_details",
 "year","cited_by","paper_url","status","Sr_No","Scopus_ID","Web_of_Science_ID","ORCID_ID","Vidwan_ID",
 "doi","wos_accession_number","verification_status","search_mode","source_query",
 "discovered_wos_researcher_id","identifier_discovery_status","identifier_evidence_count","identifier_conflict_count","verification_method","matched_author_name","matched_author_wos_id","matched_author_orcid",
 "document_types","source_types","source_title","volume","issue","page_range","publication_month","issn","eissn","isbn","publisher","publication_category"
]
CITATION_COLUMNS = [
 "faculty_name","profile_name","profile_url","year","citations","Sr_No","Scopus_ID",
 "Web_of_Science_ID","ORCID_ID","Vidwan_ID"
]
AUDIT_COLUMNS = [
 "faculty_name","query","search_mode","identity_status","records_returned","api_total_matches",
 "pages_fetched","request_count","pagination_status","search_attempts","query_attempts_json","error",
 "discovered_wos_researcher_id","identifier_discovery_status","identifier_evidence_count","identifier_conflict_count",
 "last_attempted_at","last_successful_scan_at","last_run_id"
]
DISCOVERED_IDENTIFIER_COLUMNS = [
 "faculty_name","searched_identifier_type","searched_identifier","discovered_identifier_type","discovered_identifier","matching_author_name","evidence_count","conflicting_identifier_count","discovery_status","verification_method","source"
]

def clean(v):
    if v is None: return "NA"
    s = str(v).strip()
    if not s or s.lower() in {"nan","none","null"}: return "NA"
    return s

def norm(v):
    return re.sub(r"[^a-z0-9]", "", str(v or "").lower())

def surname_of(name):
    parts = re.findall(r"[A-Za-z]+", str(name or ""))
    # Strip common honorifics before selecting surname
    parts = [p for p in parts if p.lower() not in {"dr","mr","mrs","ms","prof","miss"}]
    return parts[-1] if parts else ""

def setup_logging():
    LOG.mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO, force=True,
        format="%(asctime)s | %(levelname)s | %(message)s",
        handlers=[logging.StreamHandler(), logging.FileHandler(LOG/"clarivate_agent.log",encoding="utf-8")]
    )

logger = logging.getLogger("clarivate-v4.5")

def load_faculty():
    if not FACULTY_CSV.exists():
        raise FileNotFoundError(f"Missing input file: {FACULTY_CSV}")
    with FACULTY_CSV.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    required = {"Name_of_Faculty","Web_of_Science_ID","ORCID_ID"}
    if not rows or not required.issubset(rows[0]):
        raise ValueError(f"faculty_master.csv must contain {sorted(required)}")
    return rows

def build_query(row):
    """Prefer stable author identifiers; otherwise search author + MMCOE affiliation.

    The name-based query is a discovery query only. Returned records remain REVIEW
    until the author name is matched and a human verifies the candidate identity.
    """
    wid, oid = clean(row.get("Web_of_Science_ID")), clean(row.get("ORCID_ID"))
    if wid != "NA":
        return f"AI=({wid})", "WOS_RESEARCHER_ID"
    if oid != "NA":
        return f"AI=({oid})", "ORCID"

    faculty = clean(row.get("Name_of_Faculty"))
    name_tokens = [x for x in re.findall(r"[A-Za-z]+", faculty)
                   if x.lower() not in {"dr", "mr", "mrs", "ms", "prof", "miss"}]
    if len(name_tokens) < 2:
        return "NA", "NOT_SEARCHABLE_WITH_CURRENT_CONFIGURATION"
    surname, first_initial = name_tokens[-1], name_tokens[0][0].upper()
    org = clean(os.getenv("WOS_ORG_QUERY", "Marathwada Mitra Mandals Coll Engn"))
    if org == "NA":
        return "NA", "NOT_SEARCHABLE_WITH_CURRENT_CONFIGURATION"
    # WoS Starter supports AU (Author) and OG (Organization-Enhanced).
    # Initial wildcard broadens name discovery; author-level matching filters results.
    safe_org = org.replace('"', '\"')
    return f'AU=({surname} {first_initial}*) AND OG=("{safe_org}")', "NAME_ORG_DISCOVERY"

def first(d, *keys):
    if not isinstance(d,dict): return None
    for k in keys:
        if k in d and d[k] not in (None,"",[],{}): return d[k]
    lower={str(k).lower():v for k,v in d.items()}
    for k in keys:
        v=lower.get(k.lower())
        if v not in (None,"",[],{}): return v
    return None

def textval(v):
    if v is None: return "NA"
    if isinstance(v,(str,int,float)): return str(v).strip() or "NA"
    if isinstance(v,list):
        vals=[textval(x) for x in v]
        return "; ".join(x for x in vals if x!="NA") or "NA"
    if isinstance(v,dict):
        x=first(v,"displayName","display_name","fullName","full_name","name","value","content","text")
        return textval(x) if x is not None else json.dumps(v,ensure_ascii=False)
    return str(v)

def walk_dicts(obj):
    if isinstance(obj,dict):
        yield obj
        for v in obj.values(): yield from walk_dicts(v)
    elif isinstance(obj,list):
        for v in obj: yield from walk_dicts(v)

def collect_author_data(hit):
    """Return author-scoped identifiers; never inherit document identifiers."""
    records = []
    raw = first(hit,"names","authors","author") or []
    if isinstance(raw,dict):
        nested = first(raw,"authors","author","names")
        raw = nested if nested is not None else [raw]
    if not isinstance(raw,list): raw=[raw]
    for item in raw:
        if isinstance(item,str):
            records.append({"author_name":item,"researcher_ids":[],"orcid_ids":[],"other_identifiers":[]}); continue
        if not isinstance(item,dict): continue
        nv=first(item,"displayName","display_name","fullName","full_name","name","preferredName")
        if isinstance(nv,dict): nv=first(nv,"displayName","fullName","name","value")
        name=textval(nv) if nv else ""
        researcher_ids, orcid_ids, other_ids = [], [], []
        for d in walk_dicts(item):
            for k,v in d.items():
                if not isinstance(v,(str,int)): continue
                key=str(k).lower().replace("-","_")
                value=str(v).strip()
                if key in {"researcherid","researcher_id","rid"}: researcher_ids.append(value)
                elif key in {"orcid","orcidid","orcid_id"}: orcid_ids.append(value)
                elif key in {"authoridentifier","author_identifier"}: other_ids.append(value)
        records.append({"author_name":name,"researcher_ids":list(dict.fromkeys(researcher_ids)),
                        "orcid_ids":list(dict.fromkeys(orcid_ids)),"other_identifiers":list(dict.fromkeys(other_ids))})
    return [r for r in records if r["author_name"]]

def validate_discovered_identifier(candidate_ids, master_identifiers=()):
    """Assess candidates without promoting repeated API metadata to verified identity."""
    result=classify_identifier(candidate_ids, master_identifiers)
    result["status"]=result["classification"] # compatibility alias for legacy consumers
    return result

def discover_author_identifiers(author_records, master_identifiers=()):
    """Discover researcher IDs from already name-matched author records only."""
    candidates=[]
    for record in author_records:
        if record.get("name_match") not in {"EXACT_MATCH","STRONG_MATCH"}: continue
        for identifier in record.get("researcher_ids",[]):
            candidates.append({"identifier":identifier,"author_name":record.get("author_name","NA"),"name_match":record["name_match"]})
    verdict=validate_discovered_identifier(candidates, master_identifiers)
    verdict["author_names"]=sorted({x["author_name"] for x in candidates})
    return verdict

def get_year(hit):
    """Extract a year from recognized publication/date fields at any nesting depth.

    Raw responses are also saved so an unrecognized Clarivate schema can be
    inspected and the parser refined without spending another API request.
    """
    year_keys={"pubyear","publishyear","publicationyear","publication_year","year","publishedyear","published_year","coverdate","publicationdate","publication_date","published","date"}
    candidates=[]
    for d in walk_dicts(hit):
        for k,v in d.items():
            if str(k).lower() in year_keys and v not in (None,"",[],{}):
                if isinstance(v,dict):
                    nested=first(v,"year","date","value","displayName")
                    if nested is not None: candidates.append(nested)
                else: candidates.append(v)
    for v in candidates:
        m=re.search(r"(?<!\d)(?:19|20)\d{2}(?!\d)",str(v))
        if m: return m.group(0)
    return "NA"

def get_total(data, fallback):
    meta=first(data,"metadata","meta")
    if isinstance(meta,dict):
        v=first(meta,"total","totalRecords","total_records","totalResults","total_results","recordsFound")
        try: return int(v)
        except (ValueError,TypeError): pass
    for d in walk_dicts(data):
        for k,v in d.items():
            if str(k).lower() in {"total","totalrecords","total_records","totalresults","total_results"}:
                try: return int(v)
                except (ValueError,TypeError): pass
    # Do not substitute the current page length for a missing API total.
    # That would falsely mark a full first page as a complete result set.
    return "NA"

def extract_pub(hit,row,query,mode):
    author_records=collect_author_data(hit)
    names=[x["author_name"] for x in author_records]
    title=textval(first(hit,"title","documentTitle","document_title","titleName"))
    doi=textval(first(hit,"doi","DOI"))
    uid=textval(first(hit,"uid","UT","accessionNumber","accession_number","wosId"))
    identifiers=first(hit,"identifiers","identifier")
    if isinstance(identifiers,dict):
        if doi=="NA": doi=textval(first(identifiers,"doi","DOI"))
        if uid=="NA": uid=textval(first(identifiers,"uid","ut","accessionNumber","accession_number"))
    wid=clean(row.get("Web_of_Science_ID")); oid=clean(row.get("ORCID_ID"))
    faculty=clean(row.get("Name_of_Faculty"))
    for author in author_records: author["name_match"]=compare_author_name(faculty,author["author_name"])
    is_wos_mode=mode.startswith("WOS_RESEARCHER_ID")
    is_name_mode=mode == "NAME_ORG_DISCOVERY"
    # Compare against the identifier that was actually searched (ORCID fallback searches by ORCID).
    expected=norm(wid) if is_wos_mode else (norm(oid) if not is_name_mode else "")
    id_field="researcher_ids" if is_wos_mode else "orcid_ids"
    id_matches=[a for a in author_records if expected and any(norm(x)==expected for x in a[id_field])]
    strong=[a for a in author_records if a["name_match"] in {"EXACT_MATCH","STRONG_MATCH"}]
    # Never attribute a name-search hit to the first author just because it is first.
    selected=(id_matches or strong) if is_name_mode else (id_matches or strong or author_records[:1])
    match=selected[0] if selected else {"author_name":"NA","researcher_ids":[],"orcid_ids":[],"name_match":"NO_MATCH"}
    if is_wos_mode:
        status="VERIFIED" if id_matches and id_matches[0]["name_match"] in {"EXACT_MATCH","STRONG_MATCH","PARTIAL_MATCH"} else "REVIEW"
        method="WOS_ID_AND_NAME" if status=="VERIFIED" else "WOS_ID_OR_NAME_AMBIGUOUS"
    elif is_name_mode:
        # AU+OG narrows the document set, but does not prove the matched author owns
        # the document affiliation. Keep every name-discovery result in REVIEW.
        status="REVIEW"
        method="AUTHOR_NAME_MATCH_PLUS_MMCOE_ORG_QUERY_REVIEW" if strong else "NO_STRONG_AUTHOR_NAME_MATCH"
    else:
        # ORCID query membership is discovery context, never sufficient verification.
        status="REVIEW"
        method="ORCID_AUTHOR_ID_AND_NAME_REVIEW" if id_matches else "ORCID_NAME_AND_CANDIDATE_WOS_ID_REVIEW"
    discovery=discover_author_identifiers(author_records, [wid, oid])

    source_obj=first(hit,"source") or {}
    source=first(source_obj,"sourceTitle","title","name","displayName") if isinstance(source_obj,dict) else first(hit,"sourceTitle","source_title","sourceName")
    source_title=textval(source)
    volume=textval(first(source_obj,"volume") if isinstance(source_obj,dict) else first(hit,"volume"))
    issue=textval(first(source_obj,"issue") if isinstance(source_obj,dict) else first(hit,"issue"))
    pages_obj=first(source_obj,"pages") if isinstance(source_obj,dict) else first(hit,"pages","page")
    if isinstance(pages_obj,dict):
        page_range=textval(first(pages_obj,"range"))
        if page_range=="NA":
            begin=textval(first(pages_obj,"begin")); finish=textval(first(pages_obj,"end"))
            page_range=(begin+("-"+finish if finish!="NA" else "")) if begin!="NA" else "NA"
    else:
        page_range=textval(pages_obj)
    year=get_year(hit)
    pub_month=textval(first(source_obj,"publishMonth") if isinstance(source_obj,dict) else first(hit,"publishMonth"))
    detail="; ".join(x for x in [source_title,(f"Vol. {volume}" if volume!="NA" else ""),(f"Issue {issue}" if issue!="NA" else ""),(f"pp. {page_range}" if page_range!="NA" else ""),year if year!="NA" else ""] if x and x!="NA") or "NA"
    link=first(hit,"links","link")
    url="NA"
    if isinstance(link,dict): url=textval(first(link,"record","wos","document","self","fullRecord"))
    elif isinstance(link,list):
        for item in link:
            if isinstance(item,dict):
                rel=textval(first(item,"type","rel"))
                if "record" in rel.lower() or "wos" in rel.lower():
                    url=textval(first(item,"url","href")); break
    if url=="NA" and uid!="NA":
        url="https://www.webofscience.com/wos/woscc/full-record/" + quote(uid,safe=":")
    ids=first(hit,"identifiers") or {}
    if not isinstance(ids,dict): ids={}
    doc_types=first(hit,"types") or []
    source_types=first(hit,"sourceTypes") or []
    publisher_data=first(hit,"publishers","publisher")
    if isinstance(publisher_data,dict): publisher=textval(first(publisher_data,"name","displayName","publisherName"))
    elif isinstance(publisher_data,list): publisher="; ".join(str(x.get("name") or x.get("displayName") or "") for x in publisher_data if isinstance(x,dict)) or "NA"
    else: publisher=textval(publisher_data)
    if publisher=="NA":
        corp=first(hit.get("names",{}),"bookCorp") if isinstance(hit.get("names"),dict) else None
        if isinstance(corp,list): publisher="; ".join(str(x.get("displayName")) for x in corp if isinstance(x,dict)) or "NA"
    category="Conference" if any("proceedings" in str(x).lower() for x in source_types) or any(str(x).lower()=="meeting" for x in doc_types) else ("Journal" if any(str(x).lower() in {"article","review","early access"} for x in doc_types+source_types) else "NA")
    issn=textval(first(ids,"issn","ISSN")); eissn=textval(first(ids,"eissn","eISSN"))
    isbn=textval(first(ids,"isbn","ISBN","eisbn","eISBN"))
    serials=[x for x in [issn,eissn] if x!="NA"]
    isbn_values=[x for x in [isbn] if x!="NA"]
    serial_id="; ".join(dict.fromkeys(serials+isbn_values)) if serials or isbn_values else "NA"

    return {
        "paper_title":title, "authors":"; ".join(names) if names else "NA",
        "publication_details":detail,"year":year,"cited_by":"NA","paper_url":url,
        "status":status,"doi":doi,"wos_accession_number":uid,
        "verification_status":status,"search_mode":mode,"source_query":query,
        "discovered_wos_researcher_id":clean(discovery["candidate"]),"identifier_discovery_status":discovery["status"],
        "identifier_evidence_count":discovery["evidence_count"],"identifier_conflict_count":discovery["conflict_count"],
        "verification_method":method,"matched_author_name":clean(match["author_name"]),
        "matched_author_wos_id":clean(match["researcher_ids"][0] if match["researcher_ids"] else None),
        "matched_author_orcid":clean(match["orcid_ids"][0] if match["orcid_ids"] else None),
        "document_types":"; ".join(map(str,doc_types)) if doc_types else "NA",
        "source_types":"; ".join(map(str,source_types)) if source_types else "NA",
        "source_title":source_title,"volume":volume,"issue":issue,"page_range":page_range,
        "publication_month":pub_month,"issn":issn,"eissn":eissn,"isbn":isbn,
        "publisher":publisher,"publication_category":category,
        "_name_match":match.get("name_match","NO_MATCH")
    }

def key_for(p):
    if p["doi"]!="NA": return "doi:"+norm(p["doi"])
    if p["wos_accession_number"]!="NA": return "uid:"+norm(p["wos_accession_number"])
    return "titleyear:"+norm(p["paper_title"])+":"+p["year"]

def master_common(row):
    return {
      "Sr_No":clean(row.get("Sr_No")),
      "Scopus_ID":clean(row.get("Scopus_ID")),
      "Web_of_Science_ID":clean(row.get("Web_of_Science_ID")),
      "ORCID_ID":clean(row.get("ORCID_ID")),
      "Vidwan_ID":clean(row.get("Vidwan_ID"))
    }

def profile_row(row, query, mode, status, err="NA"):
    name=clean(row.get("Name_of_Faculty"))
    common=master_common(row)
    # Starter API does not expose the full Researcher Profile metrics/history.
    return {
      "faculty_name":name,"profile_name":name,"profile_url":"NA","verified_email":"NA",
      "affiliation":"NA",
      "research_interests":"NA","citations":"NA","citations_all":"NA",
      "citations_since_year":"NA","h_index_all":"NA","h_index_since_year":"NA",
      "i10_index_all":"NA","i10_index_since_year":"NA","citations_since_label":"NA",
      "profile_status":status,"search_query_used":query,"candidate_profiles":"NA","error":err,**common
    }


PROFILE_PLACEHOLDER_PREFIX = "Not queried"
NOT_QUERIED_ERROR = "Not queried: run stopped or API request budget limit reached before this faculty member."
LEDGER_FIELDS = ["request_number","timestamp_utc","faculty_name","query","endpoint","http_status","result_count","paginated","run_id","retry_after","error"]

def read_csv_rows(path):
    path = Path(path)
    if not path.exists(): return []
    with path.open(encoding="utf-8-sig", newline="") as f: return list(csv.DictReader(f))

def overall_status(attempts):
    """Interrupted/unrecognised outranks partial; only all-complete is COMPLETE."""
    statuses=[a["pagination_status"] for a in attempts]
    if "REQUEST_INTERRUPTED" in statuses or "UNRECOGNIZED_RESPONSE" in statuses: return "REQUEST_INTERRUPTED"
    if "PARTIAL_PAGINATION" in statuses: return "PARTIAL_PAGINATION"
    if statuses and all(x=="COMPLETE" for x in statuses): return "COMPLETE"
    return "REQUEST_INTERRUPTED"

def fetch_query(client, row, q, qmode, limit, max_pages):
    """Paginate one query. Returns (publications, attempt, stop_exception_or_None).

    An API failure never discards pages already fetched; the attempt is recorded as
    REQUEST_INTERRUPTED so it can never be mistaken for a complete search.
    """
    name=clean(row.get("Name_of_Faculty"))
    got, fetched, total, pages, status, error, stop = [], 0, "NA", 0, "NOT_STARTED", "NA", None
    try:
        for page in range(1, max_pages+1):
            data=client.documents(q, page, limit, name, qmode)
            pages+=1
            hits=first(data,"hits","records","documents")
            if hits is None: hits=[]
            if isinstance(hits,dict): hits=first(hits,"hits","records","documents") or []
            if not isinstance(hits,list):
                error="Unrecognized API response: expected hits array; inspect saved raw response before further calls."
                status, stop = "UNRECOGNIZED_RESPONSE", ApiStop(error, kind="UNRECOGNIZED_RESPONSE")
                break
            fetched+=len(hits)
            t=get_total(data,"NA")
            if t!="NA": total=t
            for hit in hits:
                pub=extract_pub(hit,row,q,qmode)
                if qmode == "NAME_ORG_DISCOVERY" and pub.get("_name_match") not in {"EXACT_MATCH", "STRONG_MATCH"}:
                    continue
                if "NA"!=pub["paper_title"] or "NA"!=pub["doi"] or "NA"!=pub["wos_accession_number"]: got.append(pub)
            if not hits: status="COMPLETE"; break
            if total!="NA" and fetched>=int(total): status="COMPLETE"; break
            if len(hits)<limit:
                status="PARTIAL_PAGINATION" if (total!="NA" and fetched<int(total)) else "COMPLETE"; break
            if page==max_pages: status="PARTIAL_PAGINATION"
    except ApiStop as e:
        status, error, stop = "REQUEST_INTERRUPTED", str(e), e
    if status=="NOT_STARTED": status="REQUEST_INTERRUPTED"
    attempt={"query":q,"search_mode":qmode,"pages_fetched":pages,"records_received":fetched,"api_total_matches":total,
             "pagination_status":status,"error":error}
    return got, attempt, stop

def not_queried_audit(row, reason=NOT_QUERIED_ERROR):
    query, mode = build_query(row)
    return {"faculty_name":clean(row.get("Name_of_Faculty")),"query":query,"search_mode":mode,"identity_status":"NOT_QUERIED",
            "records_returned":0,"api_total_matches":"NA","pages_fetched":0,"request_count":0,"pagination_status":"NOT_QUERIED",
            "search_attempts":0,"query_attempts_json":"[]","error":reason,"discovered_wos_researcher_id":"NA",
            "identifier_discovery_status":"NOT_EVALUATED","identifier_evidence_count":0,"identifier_conflict_count":0}

def not_searchable_audit(row):
    a=not_queried_audit(row, "NA"); a.update({"identity_status":NOT_SEARCHABLE,"identifier_discovery_status":"MISSING_IDENTIFIER"}); return a

def placeholder_profile(row):
    query, mode = build_query(row)
    return profile_row(row, query, mode, "SEARCH_INCONCLUSIVE", NOT_QUERIED_ERROR)

def pub_row(name, common, p):
    """Persist every field extracted from the nested WoS document response.

    Keeping these fields here is essential: extract_pub() already reads source.volume,
    source.issue, source.pages, identifiers.issn/eissn/isbn and source.publishMonth,
    but without copying them into the normalized row they disappear before CSV/Excel export.
    """
    metadata_keys = [
        "document_types", "source_types", "source_title", "volume", "issue",
        "page_range", "publication_month", "issn", "eissn", "isbn",
        "publisher", "publication_category"
    ]
    metadata = {key: clean(p.get(key)) for key in metadata_keys}
    return {"faculty_name":name,"profile_name":name,"profile_url":"NA",
            **{k:p[k] for k in ["paper_title","authors","publication_details","year","cited_by","paper_url","status"]},
            **common,"doi":p["doi"],"wos_accession_number":p["wos_accession_number"],
            "verification_status":p["verification_status"],"search_mode":p["search_mode"],"source_query":p["source_query"],
            **{k:p[k] for k in ["discovered_wos_researcher_id","identifier_discovery_status","identifier_evidence_count","identifier_conflict_count","verification_method","matched_author_name","matched_author_wos_id","matched_author_orcid"]},
            **metadata}

def publication_aliases(row):
    """Build comparable publication keys, preferring WoS UT, then DOI, then title/year."""
    faculty=norm(clean(row.get("faculty_name")))
    aliases=[]
    uid=clean(row.get("wos_accession_number"))
    doi=clean(row.get("doi"))
    title=clean(row.get("paper_title")); year=clean(row.get("year"))
    if uid!="NA": aliases.append((faculty,"uid",norm(uid)))
    if doi!="NA": aliases.append((faculty,"doi",norm(doi)))
    if title!="NA": aliases.append((faculty,"titleyear",norm(title)+":"+norm(year)))
    return aliases

def merge_publications(existing, new):
    """Merge by publication identity; preserve history, enrich known rows, append new records.

    Non-NA values from a fresh WoS response update existing metadata. Missing values never
    erase previously collected values. Existing VERIFIED status is not downgraded to REVIEW.
    """
    merged=[dict(r) for r in existing]
    index={}
    for i,row in enumerate(merged):
        for alias in publication_aliases(row): index.setdefault(alias,i)
    for incoming in new:
        aliases=publication_aliases(incoming)
        match=next((index[a] for a in aliases if a in index),None)
        if match is None:
            match=len(merged); merged.append(dict(incoming))
        else:
            current=merged[match]
            for field,value in incoming.items():
                if value is None or str(value).strip() in {"", "NA", "None", "nan"}:
                    continue
                if field in {"verification_status","status"} and current.get(field)=="VERIFIED" and value=="REVIEW":
                    continue
                current[field]=value
        for alias in aliases:
            index[alias]=match
    return merged

def merge_discovered(existing, new):
    merged=list(existing); seen={(r.get("faculty_name"),r.get("discovered_identifier"),r.get("discovery_status")) for r in existing}
    for r in new:
        k=(r.get("faculty_name"),r.get("discovered_identifier"),r.get("discovery_status"))
        if k not in seen: seen.add(k); merged.append(r)
    return merged

def search_faculty(client, row, args_limit, max_pages, allow_orcid_fallback):
    """Search one faculty member. Returns (audit, profile, publications, discovered, stop_exception)."""
    name=clean(row.get("Name_of_Faculty")); query,mode=build_query(row)
    before=client.calls; attempts=[]; active_query,active_mode=query,mode
    got, attempt, stop = fetch_query(client,row,query,mode,args_limit,max_pages); attempts.append(attempt)
    # ORCID fallback only after a COMPLETE zero-hit WoS-ID search; never after partial/interrupted.
    if (stop is None and allow_orcid_fallback and not got and attempt["pagination_status"]=="COMPLETE"
            and mode=="WOS_RESEARCHER_ID" and clean(row.get("ORCID_ID"))!="NA" and client.can_request()):
        active_query,active_mode=f"AI=({clean(row.get('ORCID_ID'))})","ORCID_FALLBACK"
        logger.info("Completed WoS-ID search returned zero records; trying ORCID fallback for %s",name)
        more, attempt2, stop = fetch_query(client,row,active_query,active_mode,args_limit,max_pages)
        attempts.append(attempt2); got.extend(more)
    pagination=overall_status(attempts)
    errors=[a["error"] for a in attempts if a["error"]!="NA"]; err="; ".join(errors) if errors else "NA"
    pages=sum(a["pages_fetched"] for a in attempts)
    totals=[int(a["api_total_matches"]) for a in attempts if a["api_total_matches"]!="NA"]
    total=sum(totals) if totals else "NA"
    seen,unique=set(),[]
    for pub in got:
        k=key_for(pub)
        if k not in seen: seen.add(k); unique.append(pub)
    got=unique
    # Only author records whose NAME also matches count as discovery evidence.
    candidate_ids=[{"identifier":p["matched_author_wos_id"],"name_match":p["_name_match"]}
                   for p in got if p.get("matched_author_wos_id") not in (None,"NA")]
    master_ids=[row.get("Web_of_Science_ID"), row.get("ORCID_ID")]
    discovery=validate_discovered_identifier(candidate_ids, master_ids)
    for p in got:
        p["discovered_wos_researcher_id"]=clean(discovery["candidate"]); p["identifier_discovery_status"]=discovery["status"]
        p["identifier_evidence_count"]=discovery["evidence_count"]; p["identifier_conflict_count"]=discovery["conflict_count"]
    discovered=[]
    eligible_discovery_statuses={"CANDIDATE_DISCOVERED_IDENTIFIER", "INDEPENDENTLY_VERIFIED_IDENTIFIER", "CONFLICTING_IDENTIFIER"}
    if active_mode.startswith("ORCID") or active_mode == "NAME_ORG_DISCOVERY":
        searched_type = "ORCID" if active_mode.startswith("ORCID") else "AUTHOR_NAME_AND_MMCOE_AFFILIATION"
        searched_value = clean(row.get("ORCID_ID")) if active_mode.startswith("ORCID") else name
        matched_wos=next((p for p in got if p.get("matched_author_wos_id")!="NA"),None)
        if discovery["classification"] in eligible_discovery_statuses:
            conflict=discovery["classification"]=="CONFLICTING_IDENTIFIER"
            discovered.append({"faculty_name":name,"searched_identifier_type":searched_type,"searched_identifier":searched_value,
              "discovered_identifier_type":"WOS_RESEARCHER_ID",
              "discovered_identifier":"; ".join(discovery["identifiers"]) if conflict else discovery["candidate"],
              "matching_author_name":matched_wos.get("matched_author_name","NA") if matched_wos else "NA","evidence_count":discovery["evidence_count"],
              "conflicting_identifier_count":discovery["conflict_count"],"discovery_status":discovery["classification"],
              "verification_method":"AUTHOR_NAME_MATCH_PLUS_AUTHOR_LEVEL_WOS_ID_REVIEW","source":"CLARIVATE_WOS_STARTER"})

        # Also capture author-level ORCIDs from the same strongly name-matched records.
        orcid_candidates=[{"identifier":p["matched_author_orcid"],"name_match":p["_name_match"]}
                          for p in got if p.get("matched_author_orcid") not in (None,"NA")]
        orcid_verdict=validate_discovered_identifier(orcid_candidates, [row.get("ORCID_ID")])
        if orcid_verdict["classification"] in eligible_discovery_statuses:
            conflict=orcid_verdict["classification"]=="CONFLICTING_IDENTIFIER"
            matched_orcid=next((p for p in got if p.get("matched_author_orcid")!="NA"),None)
            discovered.append({"faculty_name":name,"searched_identifier_type":searched_type,"searched_identifier":searched_value,
              "discovered_identifier_type":"ORCID",
              "discovered_identifier":"; ".join(orcid_verdict["identifiers"]) if conflict else orcid_verdict["candidate"],
              "matching_author_name":matched_orcid.get("matched_author_name","NA") if matched_orcid else "NA",
              "evidence_count":orcid_verdict["evidence_count"],"conflicting_identifier_count":orcid_verdict["conflict_count"],
              "discovery_status":orcid_verdict["classification"],
              "verification_method":"AUTHOR_NAME_MATCH_PLUS_AUTHOR_LEVEL_ORCID_REVIEW","source":"CLARIVATE_WOS_STARTER"})
    if got:
        statuses={p["verification_status"] for p in got}
        fs="PROFILE_MATCHED" if statuses=={"VERIFIED"} else ("PROFILE_MATCHED_WITH_REVIEW" if statuses&{"VERIFIED","REVIEW"} else "REQUIRES_MANUAL_REVIEW")
    elif pagination=="COMPLETE": fs="NO_WOS_DOCUMENTS_RETURNED"
    elif pagination=="PARTIAL_PAGINATION": fs="PARTIAL_PAGINATION"
    else: fs="SEARCH_INCONCLUSIVE"
    audit={"faculty_name":name,"query":active_query,"search_mode":active_mode,"identity_status":fs,"records_returned":len(got),
           "api_total_matches":total,"pages_fetched":pages,"request_count":client.calls-before,"pagination_status":pagination,
           "search_attempts":pages,"query_attempts_json":json.dumps(attempts,ensure_ascii=False),"error":err,
           "discovered_wos_researcher_id":clean(discovery["candidate"]),"identifier_discovery_status":discovery["status"],
           "identifier_evidence_count":discovery["evidence_count"],"identifier_conflict_count":discovery["conflict_count"]}
    profile=profile_row(row,active_query,active_mode,fs,err)
    common=master_common(row)
    return audit, profile, [pub_row(name,common,p) for p in got], discovered, stop

SUMMARY_NOTES=[
 "WoS ResearcherID AI query is primary; ORCID AI query is used when no WoS ResearcherID is supplied; faculty with neither use AU author-name plus OG MMCOE affiliation discovery.",
 "Only returned WoS documents are included as publications. DOI and WoS accession number are retained for record identity/deduplication.",
 "VERIFIED requires a matching author-level WoS Researcher ID and an author-name match. ORCID and AU+OG name-discovery results remain REVIEW. Candidate identifiers are never written into faculty_master.csv.",
 "Starter API does not provide researcher-profile metrics or year-by-year citation history. Those fields are NA/empty, not inferred.",
 "A completed zero-hit query means no documents were returned for that query, not proof that the faculty member has never published.",
 "Raw successful API responses are saved under output/raw_api_responses/ and are never deleted by the agent.",
 "All run-level counts are derived from the audit (one record per faculty). REQUEST_INTERRUPTED counts as incomplete pagination.",
 "current_run_api_request_count counts only this execution; historical_ledger_request_count is the full append-only ledger.",
]

def normalize_audit_status(record):
    """A search with zero HTTP requests was never interrupted at the API layer.

    In particular, budget exhaustion before the first request must be reported as
    NOT_QUERIED, not REQUEST_INTERRUPTED. Keep the original reason in `error`.
    """
    item=dict(record)
    try:
        request_count=int(item.get("request_count",0) or 0)
    except (TypeError, ValueError):
        request_count=0
    if item.get("pagination_status") in {"REQUEST_INTERRUPTED", "UNRECOGNIZED_RESPONSE"} and request_count == 0:
        item.update({"pagination_status":"NOT_QUERIED", "identity_status":"NOT_QUERIED",
                     "pages_fetched":0, "search_attempts":0,
                     "query_attempts_json":"[]", "discovered_wos_researcher_id":"NA",
                     "identifier_discovery_status":"NOT_EVALUATED",
                     "identifier_evidence_count":0, "identifier_conflict_count":0})
    return item


CENTRAL_OUTPUT_COLUMNS = [
 "Sr. No.","Name of Department","Name of Faculty","Author(s)","Journal/\n conference",
 "National/\n International","Name of Journal/ Conference","Title of paper",
 "Volume & Issue number, Page number","Month and Year of Paper Publication",
 "URL of Journal/Conference","URL of the research paper","ISSN/ISBN Number",
 "Q1/Q2/Q3/Q4","Impact Factor","Is Journal/conference Indexed",
 "Cite this ( plain Text)","Number of Citations received till date",
 "Indexing (mention as WoS/Scopus) proof"
]

def central_output_rows(pubs):
    """Map only fields present in the WoS document response; never infer unsupported values."""
    rows=[]
    for idx,pub in enumerate(pubs,1):
        category=clean(pub.get("publication_category"))
        source=clean(pub.get("source_title"))
        volume=clean(pub.get("volume")); issue=clean(pub.get("issue")); pages=clean(pub.get("page_range"))
        vol_issue=" ".join(x for x in [f"Vol. {volume}" if volume!="NA" else "",f"Issue {issue}" if issue!="NA" else "",f"pp. {pages}" if pages!="NA" else ""] if x) or "NA"
        month=clean(pub.get("publication_month")); year=clean(pub.get("year"))
        date=" ".join(x for x in [month,year] if x!="NA") or "NA"
        doi=clean(pub.get("doi")); authors=clean(pub.get("authors")); title=clean(pub.get("paper_title"))
        citation="; ".join(x for x in [authors,title,source,vol_issue,date,("DOI: "+doi if doi!="NA" else "")] if x and x!="NA") or "NA"
        ids=[]
        for key in ("issn","eissn","isbn"):
            value=clean(pub.get(key))
            if value!="NA" and value not in ids: ids.append(value)
        rows.append({
          "Sr. No.":idx,"Name of Department":"NA","Name of Faculty":clean(pub.get("faculty_name")),
          "Author(s)":authors,"Journal/\n conference":category,"National/\n International":"NA",
          "Name of Journal/ Conference":source,"Title of paper":title,
          "Volume & Issue number, Page number":vol_issue,"Month and Year of Paper Publication":date,
          "URL of Journal/Conference":"NA","URL of the research paper":clean(pub.get("paper_url")),
          "ISSN/ISBN Number":"; ".join(ids) if ids else "NA","Q1/Q2/Q3/Q4":"NA","Impact Factor":"NA",
          "Is Journal/conference Indexed":"WoS Indexed" if clean(pub.get("wos_accession_number"))!="NA" else "NA",
          "Cite this ( plain Text)":citation,"Number of Citations received till date":"NA",
          "Indexing (mention as WoS/Scopus) proof":clean(pub.get("paper_url"))
        })
    return rows


WOS_JOURNAL_COLUMNS = [
    "Sr. No.", "Name of Faculty", "National/ International", "Name of Journal",
    "Title of paper", "Author(s)", "Volume & Issue number", "Date of Paper Publication",
    "URL of Journal (Official Website)", "Research Paper Published (Yes /No)",
    "URL of the Published Research Paper", "Indexing (Yes /No)", "Proof of Indexing",
    "ISSN/ISBN Number", "Publisher", "Attachment (If Any)"
]
WOS_CONFERENCE_COLUMNS = [
    "Sr. No.", "Name of Faculty", "National/ International", "Name of Conference",
    "Venue (Organizing Institute Name)", "Title of paper", "Author(s)",
    "Presented and Accepted (Yes /No)", "Date of Paper Publication",
    "URL of Conference (Official Website)", "Research Paper Published (Yes /No)",
    "URL of the Published Research Paper", "Indexing (Yes /No)", "Proof of Indexing",
    "ISSN/ISBN Number", "Certificate", "Attachment (If Any)"
]

def _publication_date(pub):
    month, year = clean(pub.get("publication_month")), clean(pub.get("year"))
    return " ".join(x for x in (month, year) if x != "NA") or "NA"

def _publication_landing_url(pub):
    doi = clean(pub.get("doi"))
    return ("https://doi.org/" + doi) if doi != "NA" else "NA"

def _publication_serial(pub):
    values = []
    for key in ("issn", "eissn", "isbn"):
        value = clean(pub.get(key))
        if value != "NA" and value not in values:
            values.append(value)
    return "; ".join(values) if values else "NA"

def wos_journal_rows(pubs):
    """Map confirmed WoS journal records to the college's WoS Journal schema."""
    rows = []
    for pub in pubs:
        if clean(pub.get("publication_category")).lower() != "journal":
            continue
        volume, issue = clean(pub.get("volume")), clean(pub.get("issue"))
        vol_issue = " ".join(x for x in (
            ("Vol. " + volume) if volume != "NA" else "",
            ("Issue " + issue) if issue != "NA" else ""
        ) if x) or "NA"
        record_url = clean(pub.get("paper_url"))
        paper_url = _publication_landing_url(pub)
        rows.append({
            "Sr. No.": len(rows) + 1, "Name of Faculty": clean(pub.get("faculty_name")),
            "National/ International": "NA", "Name of Journal": clean(pub.get("source_title")),
            "Title of paper": clean(pub.get("paper_title")), "Author(s)": clean(pub.get("authors")),
            "Volume & Issue number": vol_issue, "Date of Paper Publication": _publication_date(pub),
            "URL of Journal (Official Website)": "NA",
            "Research Paper Published (Yes /No)": "Yes",
            "URL of the Published Research Paper": paper_url,
            "Indexing (Yes /No)": "Yes" if record_url != "NA" else "NA",
            "Proof of Indexing": record_url, "ISSN/ISBN Number": _publication_serial(pub),
            "Publisher": clean(pub.get("publisher")), "Attachment (If Any)": "NA"
        })
    return rows

def wos_conference_rows(pubs):
    """Map confirmed WoS conference/proceedings records to the college schema."""
    rows = []
    for pub in pubs:
        if clean(pub.get("publication_category")).lower() != "conference":
            continue
        record_url = clean(pub.get("paper_url"))
        paper_url = _publication_landing_url(pub)
        rows.append({
            "Sr. No.": len(rows) + 1, "Name of Faculty": clean(pub.get("faculty_name")),
            "National/ International": "NA", "Name of Conference": clean(pub.get("source_title")),
            "Venue (Organizing Institute Name)": "NA", "Title of paper": clean(pub.get("paper_title")),
            "Author(s)": clean(pub.get("authors")), "Presented and Accepted (Yes /No)": "NA",
            "Date of Paper Publication": _publication_date(pub),
            "URL of Conference (Official Website)": "NA",
            "Research Paper Published (Yes /No)": "Yes",
            "URL of the Published Research Paper": paper_url,
            "Indexing (Yes /No)": "Yes" if record_url != "NA" else "NA",
            "Proof of Indexing": record_url, "ISSN/ISBN Number": _publication_serial(pub),
            "Certificate": "NA", "Attachment (If Any)": "NA"
        })
    return rows

def finalize_outputs(all_rows, out, audit_by_name, profiles_by_name, pubs, discovered, citations, current_run_requests, run_id):
    """Write every output from one consistent in-memory state (audit has exactly one row per faculty)."""
    out=Path(out); out.mkdir(parents=True, exist_ok=True)
    names=[clean(r.get("Name_of_Faculty")) for r in all_rows]
    audit=[normalize_audit_status(audit_by_name[n]) if n in audit_by_name else not_queried_audit(r) for n,r in zip(names,all_rows)]
    profiles=[profiles_by_name[n] if n in profiles_by_name else placeholder_profile(r) for n,r in zip(names,all_rows)]
    # Keep profile-level state aligned with the canonical faculty audit.
    audit_lookup={r["faculty_name"]:r for r in audit}
    for profile in profiles:
        status=audit_lookup.get(profile.get("faculty_name"),{}).get("pagination_status")
        if status == "NOT_QUERIED":
            profile["profile_status"]="NOT_QUERIED"
    ledger=read_ledger(out/LEDGER_NAME)
    write_csv(out/"clarivate_faculty_publications.csv",PUBLICATION_COLUMNS,pubs)
    write_csv(out/"clarivate_discovered_identifiers.csv",DISCOVERED_IDENTIFIER_COLUMNS,discovered)
    write_csv(out/"clarivate_run_audit.csv",AUDIT_COLUMNS,audit)
    write_workbook(out/"clarivate_mmcoe_profile_data.xlsx",[("Faculty Profiles",PROFILE_COLUMNS,profiles),("Publications",PUBLICATION_COLUMNS,pubs),
                   ("Citation History",CITATION_COLUMNS,citations),("Run Audit",AUDIT_COLUMNS,audit)])
    central_rows=central_output_rows(pubs)
    write_csv(out/"clarivate_output.csv",CENTRAL_OUTPUT_COLUMNS,central_rows)
    journal_rows = wos_journal_rows(pubs)
    conference_rows = wos_conference_rows(pubs)
    write_csv(out/"clarivate_wos_journal.csv", WOS_JOURNAL_COLUMNS, journal_rows)
    write_csv(out/"clarivate_wos_conference.csv", WOS_CONFERENCE_COLUMNS, conference_rows)
    write_workbook(out/"clarivate_wos_journal.xlsx", [("WoS Journal", WOS_JOURNAL_COLUMNS, journal_rows)])
    write_workbook(out/"clarivate_wos_conference.xlsx", [("WoS Conference", WOS_CONFERENCE_COLUMNS, conference_rows)])
    write_workbook(out/"clarivate_output.xlsx",[("Central Output",CENTRAL_OUTPUT_COLUMNS,central_rows),
                   ("Publications Raw",PUBLICATION_COLUMNS,pubs),("Faculty Profiles",PROFILE_COLUMNS,profiles),
                   ("Citation History",CITATION_COLUMNS,citations),("Run Audit",AUDIT_COLUMNS,audit),
                   ("Discovered Identifiers",DISCOVERED_IDENTIFIER_COLUMNS,discovered)])
    # Keep validation statistics inside the run summary, but do not emit the
    # separate faculty_test_matrix.csv or faculty_validation_report.json files.
    validation_tmp = out/".validation_tmp"
    validation_tmp.mkdir(exist_ok=True)
    try:
        _, report=write_validation_outputs(validation_tmp,all_rows,audit,pubs,discovered,ledger,current_run_requests)
    finally:
        import shutil
        shutil.rmtree(validation_tmp, ignore_errors=True)
    counts=summarize_audit(audit,names)
    summary={"source":"CLARIVATE_WOS_STARTER","run_date":datetime.now().astimezone().date().isoformat(),"run_id":run_id,
      "faculty_input_count":len(all_rows),**counts,"faculty_rows_written":len(profiles),"publication_count":len(pubs),
      "discovered_identifier_count":len(discovered),"current_run_api_request_count":current_run_requests,
      "historical_ledger_request_count":len(ledger),"citation_history_rows":len(citations),
      "faculty_validation":report,"notes":SUMMARY_NOTES,"faculty_audit":audit}
    (out/"clarivate_run_summary.json").write_text(json.dumps(summary,indent=2,ensure_ascii=False),encoding="utf-8")
    return summary

def read_workbook_sheet(path, sheet_name):
    """Read a retained workbook sheet so redundant profile/citation CSVs are unnecessary."""
    path = Path(path)
    if not path.exists():
        return []
    try:
        from openpyxl import load_workbook
        wb = load_workbook(path, read_only=True, data_only=True)
        if sheet_name not in wb.sheetnames:
            wb.close()
            return []
        ws = wb[sheet_name]
        values = ws.iter_rows(values_only=True)
        headers = next(values, ())
        rows = []
        for values_row in values:
            if not values_row or all(v is None for v in values_row):
                continue
            rows.append({str(k): ("" if v is None else str(v)) for k, v in zip(headers, values_row) if k is not None})
        wb.close()
        return rows
    except Exception as exc:
        logger.warning("Could not read %s sheet from %s: %s", sheet_name, path.name, exc)
        return []


def load_state(out):
    out=Path(out)
    workbook = out/"clarivate_output.xlsx"
    profiles = read_workbook_sheet(workbook, "Faculty Profiles")
    citations = read_workbook_sheet(workbook, "Citation History")
    return {"audit":{r["faculty_name"]:r for r in read_csv_rows(out/"clarivate_run_audit.csv")},
            "profiles":{r["faculty_name"]:r for r in profiles},
            "pubs":read_csv_rows(out/"clarivate_faculty_publications.csv"),
            "discovered":read_csv_rows(out/"clarivate_discovered_identifiers.csv"),
            "citations":citations}

def rebuild_publications_from_raw(all_rows, out=OUT, existing=None):
    """Re-extract publication metadata from saved successful /documents JSON files offline.

    This repairs normalized exports when older pub_row() versions dropped fields after
    extraction. It does not contact Clarivate and does not alter the request ledger.
    """
    out=Path(out)
    raw_dir=out/"raw_api_responses"
    if not raw_dir.exists():
        return list(existing or [])
    faculty_by_name={clean(r.get("Name_of_Faculty")):r for r in all_rows}
    rebuilt=[]
    for raw_path in sorted(raw_dir.glob("*.json")):
        try:
            envelope=json.loads(raw_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning("Skipping unreadable raw response: %s",raw_path.name)
            continue
        if int(envelope.get("http_status",200) or 200) != 200:
            continue
        faculty_name=clean(envelope.get("faculty_name_context"))
        row=faculty_by_name.get(faculty_name)
        if row is None:
            continue
        response=envelope.get("response") or {}
        hits=first(response,"hits","records","documents") or []
        if isinstance(hits,dict): hits=first(hits,"hits","records","documents") or []
        if not isinstance(hits,list):
            continue
        query=clean(envelope.get("query"))
        mode=clean(envelope.get("search_mode"))
        for hit in hits:
            try:
                extracted=extract_pub(hit,row,query,mode)
                if extracted.get("paper_title")!="NA" or extracted.get("wos_accession_number")!="NA":
                    rebuilt.append(pub_row(faculty_name,master_common(row),extracted))
            except Exception as exc:
                logger.warning("Could not parse publication in %s: %s",raw_path.name,exc)
    # Saved successful raw responses are the source of truth for offline rebuilds.
    # Do not merge stale normalized rows from an older/different scan into this result.
    # Historical coverage is retained because raw_api_responses is append-only.
    merged=merge_publications([],rebuilt)
    logger.info("Offline raw-response recovery: %d publication rows parsed from saved JSON; %d unique rows rebuilt; 0 API requests.",len(rebuilt),len(merged))
    return merged


def reconcile_existing(all_rows, out=OUT):
    """Offline: rebuild exports from normalized data plus saved raw JSON; makes no API request."""
    st=load_state(out)
    pubs=rebuild_publications_from_raw(all_rows,out,st["pubs"])
    return finalize_outputs(all_rows,out,st["audit"],st["profiles"],pubs,st["discovered"],st["citations"],0,"RECONCILE_OFFLINE")

def run_agent(all_rows, client, out=OUT, rows=None, limit=50, max_pages=MAX_PAGES, allow_orcid_fallback=False, force=False, run_id="", incremental=False):
    """Run searches. Incremental mode re-queries completed faculty and merges new metadata safely."""
    out=Path(out); rows=all_rows if rows is None else rows
    st=load_state(out); audit_by_name, profiles_by_name = dict(st["audit"]), dict(st["profiles"])
    new_pubs, new_disc, stop = [], [], None
    for idx,row in enumerate(rows,1):
        name=clean(row.get("Name_of_Faculty")); query,mode=build_query(row)
        if mode=="NOT_SEARCHABLE_WITH_CURRENT_CONFIGURATION":
            audit_by_name[name]=not_searchable_audit(row)
            profiles_by_name[name]=profile_row(row,query,mode,mode,"No usable author name or configured organization query.")
            continue
        prior=audit_by_name.get(name)
        if not force and prior and prior.get("pagination_status")=="COMPLETE":
            logger.info("[%d/%d] %s: already COMPLETE in previous run; skipped (resume).",idx,len(rows),name); continue
        if stop is not None: break
        logger.info("[%d/%d] %s | %s",idx,len(rows),name,query)
        audit,profile,pubs,disc,stop=search_faculty(client,row,limit,max_pages,allow_orcid_fallback)
        attempted_at=datetime.now().astimezone().isoformat(timespec="seconds")
        audit["last_attempted_at"]=attempted_at
        audit["last_run_id"]=run_id or "NA"
        if audit.get("pagination_status")=="COMPLETE":
            audit["last_successful_scan_at"]=attempted_at
            audit_by_name[name]=audit; profiles_by_name[name]=profile
        elif prior and prior.get("pagination_status")=="COMPLETE":
            # Keep the last known-good audit/profile, but record the failed refresh attempt.
            preserved=dict(prior)
            preserved["last_attempted_at"]=attempted_at
            preserved["last_run_id"]=run_id or "NA"
            audit_by_name[name]=preserved
            logger.warning("%s: refresh incomplete; preserving earlier COMPLETE audit and profile.",name)
        else:
            audit_by_name[name]=audit; profiles_by_name[name]=profile
        if stop: logger.error("%s",stop)
        new_pubs+=pubs; new_disc+=disc
        if stop: logger.warning("Stopping all remaining faculty searches to protect quota.")
    return finalize_outputs(all_rows,out,audit_by_name,profiles_by_name,merge_publications(st["pubs"],new_pubs),
                            merge_discovered(st["discovered"],new_disc),st["citations"],client.calls,run_id)

def build_client(out=OUT, max_requests=MAX_REQUESTS, run_id=""):
    from src.api.ledger import append_ledger_rows
    ledger_path=Path(out)/LEDGER_NAME
    return ClarivateClient(API_KEY,API_BASE,DB,budget=max_requests,interval_seconds=INTERVAL,raw_dir=Path(out)/"raw_api_responses",
        ledger_sink=lambda e: append_ledger_rows(ledger_path,[e]),start_request_number=max_request_number(ledger_path),
        run_id=run_id,total_fn=lambda d: get_total(d,"NA"))

def main():
    setup_logging()
    ap=argparse.ArgumentParser(description="MMCOE Clarivate WoS Starter agent. Never modifies faculty_master.csv.")
    ap.add_argument("--faculty-limit",type=int,default=0,help="Test first N faculty; 0=all")
    ap.add_argument("--faculty-name",default="",help="Process only the faculty whose name contains this text (single-faculty test)")
    ap.add_argument("--limit",type=int,default=50,choices=range(1,51))
    ap.add_argument("--max-pages",type=int,default=MAX_PAGES)
    ap.add_argument("--max-requests",type=int,default=0,help="Lower the per-run request budget (can never exceed the configured ceiling)")
    ap.add_argument("--offline-validation","--reconcile-existing",dest="offline",action="store_true",
                    help="No API requests: rebuild audit/summary/Excel from saved outputs and raw responses.")
    ap.add_argument("--allow-orcid-fallback",action="store_true",help="ORCID query after a COMPLETE zero-hit WoS-ID query; off by default.")
    modes=ap.add_mutually_exclusive_group()
    modes.add_argument("--force-rerun",action="store_true",help="Re-query selected faculty already COMPLETE in previous outputs.")
    modes.add_argument("--incremental",action="store_true",help="Re-query eligible faculty and merge new/updated publications without deleting history.")
    args=ap.parse_args()
    OUT.mkdir(exist_ok=True)
    all_rows=load_faculty()
    if args.offline:
        s=reconcile_existing(all_rows); logger.info("Offline reconcile: %d audit records, 0 API requests.",s["faculty_audit_records"]); return
    if not API_KEY: raise SystemExit("Missing CLARIVATE_API_KEY in local .env; never paste the key into chat.")
    rows=all_rows
    if args.faculty_name: rows=[r for r in all_rows if args.faculty_name.lower() in clean(r.get("Name_of_Faculty")).lower()]
    if args.faculty_limit: rows=rows[:args.faculty_limit]
    if not rows: raise SystemExit("No faculty matched the selection.")
    budget=min(MAX_REQUESTS,args.max_requests) if args.max_requests>0 else MAX_REQUESTS
    run_id=datetime.now(timezone.utc).strftime("RUN_%Y%m%dT%H%M%SZ")
    client=build_client(OUT,budget,run_id)
    s=run_agent(all_rows,client,OUT,rows,args.limit,args.max_pages,args.allow_orcid_fallback,
                args.force_rerun or args.incremental,run_id,incremental=args.incremental)
    logger.info("Done: %d audit records, %d publications, %d API requests this run (%d in historical ledger).",
                s["faculty_audit_records"],s["publication_count"],s["current_run_api_request_count"],s["historical_ledger_request_count"])

if __name__=="__main__": main()
