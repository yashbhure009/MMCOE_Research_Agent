"""Offline-safe classification and reconciliation for every faculty row."""
import json
import re
from collections import Counter
from src.exporters.csv_exporter import write_csv
from src.processing.normalization import clean

MATRIX_COLUMNS = ["Faculty_Name","WoS_ID","ORCID","Scopus_ID","VIDWAN_ID","Identifier_Category","Supported_Search_Method","Test_Priority","Test_Status","API_Requests","Publications_Found","Pagination_Status","Verification_Summary","Notes"]
# Clarivate ResearcherID prefixes in the supplied master range from one to
# three letters (for example Q-9333-2016 and AAB-5403-2020).
WOS_RE = re.compile(r"^[A-Za-z]{1,3}-\d{4}-\d{4}$")
ORCID_RE = re.compile(r"^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$", re.I)

NOT_SEARCHABLE = "NOT_SEARCHABLE_WITH_CURRENT_CONFIGURATION"
# REQUEST_INTERRUPTED (and an unrecognised response) are incomplete pagination, exactly like PARTIAL_PAGINATION.
INCOMPLETE_PAGINATION = {"PARTIAL_PAGINATION", "REQUEST_INTERRUPTED", "UNRECOGNIZED_RESPONSE"}

def _int(value):
    try: return int(value)
    except (TypeError, ValueError): return 0

def summarize_audit(audit, faculty_names=None):
    """Every run-level count is derived from the audit, so audit and summary cannot disagree."""
    audit=list(audit); status=Counter(x.get("pagination_status") for x in audit)
    not_searchable=sum(x.get("search_mode")==NOT_SEARCHABLE for x in audit)
    not_queried=sum(x.get("pagination_status")=="NOT_QUERIED" and x.get("search_mode")!=NOT_SEARCHABLE for x in audit)
    complete=status.get("COMPLETE",0); partial=status.get("PARTIAL_PAGINATION",0)
    interrupted=status.get("REQUEST_INTERRUPTED",0)+status.get("UNRECOGNIZED_RESPONSE",0)
    other=len(audit)-(complete+partial+interrupted+not_searchable+not_queried)
    names=[x.get("faculty_name") for x in audit]
    one_each = len(names)==len(set(names)) and (faculty_names is None or sorted(names)==sorted(faculty_names))
    return {"faculty_audit_records":len(audit),"one_audit_record_per_faculty":one_each,
            "faculty_complete":complete,"faculty_partial_pagination":partial,"faculty_request_interrupted":interrupted,
            "faculty_incomplete_pagination":partial+interrupted,"faculty_not_searchable":not_searchable,
            "faculty_not_queried_budget_or_stop":not_queried,"faculty_other_status":other,
            "faculty_queried":complete+partial+interrupted+other,
            "audit_records_returned_total":sum(_int(x.get("records_returned")) for x in audit),
            "audit_reconciled":bool(one_each and other==0 and complete+partial+interrupted+not_searchable+not_queried==len(audit)),
            "pagination_status_counts":dict(sorted((str(k),v) for k,v in status.items()))}

def present(row, key): return clean(row.get(key)) != "NA"
def is_valid_wos(value): return bool(WOS_RE.fullmatch(clean(value)))
def is_valid_orcid(value): return bool(ORCID_RE.fullmatch(clean(value)))

def classify_faculty(row):
    """Return all present identifier types, with only supported API search selected."""
    wos, orcid = clean(row.get("Web_of_Science_ID")), clean(row.get("ORCID_ID"))
    scopus, vidwan = clean(row.get("Scopus_ID")), clean(row.get("Vidwan_ID"))
    types=[]
    if wos != "NA": types.append("WOS_RESEARCHER_ID" if is_valid_wos(wos) else "MALFORMED_WOS_ID")
    if orcid != "NA": types.append("ORCID" if is_valid_orcid(orcid) else "MALFORMED_ORCID")
    if scopus != "NA": types.append("SCOPUS_ID")
    if vidwan != "NA": types.append("VIDWAN_ID")
    category="+".join(types) if types else "NO_IDENTIFIERS"
    if is_valid_wos(wos): method, priority, note="WOS_RESEARCHER_ID_SEARCH",1,"WoS ResearcherID is preferred; ORCID retained as corroborating evidence."
    elif is_valid_orcid(orcid): method, priority, note="ORCID_SEARCH",2,"ORCID query is supported; returned associations require review unless independently verified."
    elif scopus != "NA" or vidwan != "NA": method, priority, note="UNSUPPORTED_IDENTIFIER_ONLY",4,"Scopus and VIDWAN identifiers are not valid Starter API author-search identifiers."
    else: method, priority, note="NOT_SEARCHABLE_WITH_CURRENT_CONFIGURATION",5,"No valid supported WoS ResearcherID or ORCID; no reliable name-only search is configured."
    return {"Faculty_Name":clean(row.get("Name_of_Faculty")),"WoS_ID":wos,"ORCID":orcid,"Scopus_ID":scopus,"VIDWAN_ID":vidwan,"Identifier_Category":category,"Supported_Search_Method":method,"Test_Priority":priority,"Notes":note}

def matrix_and_report(rows, audit=(), publications=(), discovered=(), ledger=(), current_run_requests=0):
    audit_by_name={x.get("faculty_name"):x for x in audit}; pubs_by_name={}
    for publication in publications: pubs_by_name.setdefault(publication.get("faculty_name"),[]).append(publication)
    ledger_by_name=Counter(x.get("faculty_name") for x in ledger); matrix=[]
    for row in rows:
        item=classify_faculty(row); name=item["Faculty_Name"]; record=audit_by_name.get(name); pubs=pubs_by_name.get(name,[])
        if item["Supported_Search_Method"] in {"UNSUPPORTED_IDENTIFIER_ONLY","NOT_SEARCHABLE_WITH_CURRENT_CONFIGURATION"}: status="NOT_SEARCHABLE_WITH_CURRENT_CONFIGURATION"; pagination="NOT_QUERIED"
        elif record is None: status="NOT_QUERIED_BUDGET_LIMIT"; pagination="NOT_QUERIED"
        else:
            pagination=record.get("pagination_status","FAILED")
            if int(record.get("request_count",0) or 0)==0 and "budget" in str(record.get("error","")).lower(): status="NOT_QUERIED_BUDGET_LIMIT"
            elif pagination=="COMPLETE": status="NO_PUBLICATIONS_FOUND" if not pubs else "COMPLETE"
            elif pagination in INCOMPLETE_PAGINATION: status="PARTIAL"
            else: status="FAILED"
        verification=Counter(x.get("verification_status","REVIEW") for x in pubs)
        item.update({"Test_Status":status,"API_Requests":ledger_by_name.get(name,record.get("request_count",0) if record else 0),"Publications_Found":len(pubs),"Pagination_Status":pagination,"Verification_Summary":("; ".join(f"{k}:{v}" for k,v in sorted(verification.items())) or "NA")}); matrix.append(item)
    categories=Counter(x["Identifier_Category"] for x in matrix); statuses=Counter(x["Test_Status"] for x in matrix); pagination=Counter(x["Pagination_Status"] for x in matrix)
    all_pubs=[p for values in pubs_by_name.values() for p in values]; classifications=Counter(x.get("discovery_status") for x in discovered)
    report={"total_faculty_in_master":len(rows),"faculty_with_wos_ids":sum(present(x,"Web_of_Science_ID") for x in rows),"faculty_with_orcids":sum(present(x,"ORCID_ID") for x in rows),"faculty_with_scopus_ids":sum(present(x,"Scopus_ID") for x in rows),"faculty_with_vidwan_ids":sum(present(x,"Vidwan_ID") for x in rows),"faculty_without_identifiers":sum(not any(present(x,k) for k in ("Web_of_Science_ID","ORCID_ID","Scopus_ID","Vidwan_ID")) for x in rows),"faculty_by_identifier_category":dict(sorted(categories.items())),"faculty_test_status":dict(sorted(statuses.items())),"faculty_tested":sum(x["Test_Status"] in {"COMPLETE","PARTIAL","FAILED","NO_PUBLICATIONS_FOUND","REVIEW_REQUIRED"} for x in matrix),"faculty_not_tested":sum(x["Test_Status"]=="NOT_QUERIED_BUDGET_LIMIT" for x in matrix),"faculty_not_searchable":sum(x["Test_Status"]=="NOT_SEARCHABLE_WITH_CURRENT_CONFIGURATION" for x in matrix),"publications_retrieved":len(all_pubs),"verified_publications":sum(x.get("verification_status")=="VERIFIED" for x in all_pubs),"review_publications":sum(x.get("verification_status")=="REVIEW" for x in all_pubs),"mismatched_publications":sum(x.get("verification_status") in {"MISMATCH","NO_MATCH"} for x in all_pubs),"candidate_identifiers_discovered":classifications.get("CANDIDATE_DISCOVERED_IDENTIFIER",0),"identifier_conflicts":classifications.get("CONFLICTING_IDENTIFIER",0),"api_requests_current_run":current_run_requests,"api_requests_historical_ledger":len(ledger),"pagination_completion_statistics":dict(sorted(pagination.items())),"errors":[x.get("error") for x in audit if x.get("error") not in (None,"","NA")]}
    return matrix, report

def write_validation_outputs(output_dir, rows, audit=(), publications=(), discovered=(), ledger=(), current_run_requests=0):
    matrix, report=matrix_and_report(rows,audit,publications,discovered,ledger,current_run_requests)
    write_csv(output_dir / "faculty_test_matrix.csv", MATRIX_COLUMNS, matrix)
    (output_dir / "faculty_validation_report.json").write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding="utf-8")
    return matrix, report
