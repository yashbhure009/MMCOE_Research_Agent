"""Offline tests: mocked HTTP only. No live API request and no write to the real output/ directory."""
import csv, importlib.util, json, shutil
from pathlib import Path
import pytest
import requests

from src.api.clarivate_client import ClarivateClient
from src.api.errors import ApiStop
from src.api.ledger import append_ledger_rows, read_ledger, max_request_number, LEDGER_COLUMNS
from src.api.rate_limiter import RequestBudget, RequestBudgetExceeded
from src.validation.faculty_validation import summarize_audit, matrix_and_report

ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location("agent", ROOT / "main.py")
agent = importlib.util.module_from_spec(spec); spec.loader.exec_module(agent)
KALPANA = json.loads((ROOT / "data/fixtures/kalpana_wos_response.json").read_text(encoding="utf-8"))["response"]
AARTI = json.loads((ROOT / "data/fixtures/aarti_orcid_response.json").read_text(encoding="utf-8"))["response"]


class Resp:
    def __init__(self, status=200, payload=None, headers=None, bad_json=False):
        self.status_code, self._p, self.headers, self._bad = status, payload, headers or {}, bad_json
        self.ok = status < 400
    def json(self):
        if self._bad: raise ValueError("not json")
        return self._p


class FakeSession:
    def __init__(self, *responses):
        self.headers, self.responses, self.calls = {}, list(responses), []
    def get(self, url, params=None, timeout=None):
        self.calls.append(params)
        item = self.responses.pop(0)
        if isinstance(item, Exception): raise item
        return item


def make_client(session, budget=5, tmp=None, **kw):
    return ClarivateClient("TEST-KEY", budget=budget, session=session, sleep=lambda s: None, **kw)


def master_rows():
    with (ROOT / "data/faculty_master.csv").open(encoding="utf-8-sig", newline="") as h:
        return list(csv.DictReader(h))


def seed_output(tmp_path):
    out = tmp_path / "output"; shutil.copytree(ROOT / "output", out, ignore=shutil.ignore_patterns("raw_api_responses"))
    return out


# ---- request limits ----
def test_budget_cannot_be_exceeded():
    s = FakeSession(Resp(payload={"hits": []}), Resp(payload={"hits": []}))
    c = make_client(s, budget=2)
    c.documents("q"); c.documents("q")
    with pytest.raises(RequestBudgetExceeded):
        c.documents("q")
    assert len(s.calls) == 2 and c.calls == 2


def test_interval_is_enforced_between_requests():
    sleeps, now = [], [100.0]
    b = RequestBudget(3, 1.5, sleep=sleeps.append, clock=lambda: now[0])
    b.reserve(); now[0] += 0.5; b.reserve()
    assert sleeps and abs(sleeps[0] - 1.0) < 1e-9


# ---- HTTP errors: one attempt, no retry, ledgered ----
@pytest.mark.parametrize("status,kind", [(401, "HTTP_401"), (403, "HTTP_403"), (429, "HTTP_429"), (500, "HTTP_5XX"), (503, "HTTP_5XX")])
def test_http_errors_stop_without_retry(status, kind):
    s = FakeSession(Resp(status, headers={"Retry-After": "30"}), Resp(payload={"hits": []}))
    c = make_client(s)
    with pytest.raises(ApiStop) as e:
        c.documents("q", faculty="X")
    assert e.value.kind == kind and len(s.calls) == 1          # never retried
    assert c.ledger[-1]["http_status"] == status and c.ledger[-1]["faculty_name"] == "X"


def test_429_records_retry_after_and_does_not_retry():
    s = FakeSession(Resp(429, headers={"Retry-After": "120"}), Resp(payload={}))
    c = make_client(s)
    with pytest.raises(ApiStop) as e:
        c.documents("q")
    assert e.value.retry_after == "120" and "Retry-After=120" in str(e.value)
    assert c.ledger[-1]["retry_after"] == "120" and len(s.calls) == 1


def test_timeout_and_transport_error_are_ledgered_and_not_retried():
    s = FakeSession(requests.Timeout(), requests.ConnectionError())
    c = make_client(s)
    with pytest.raises(ApiStop) as e1: c.documents("q")
    with pytest.raises(ApiStop) as e2: c.documents("q")
    assert (e1.value.kind, e2.value.kind) == ("TIMEOUT", "TRANSPORT_ERROR")
    assert [x["http_status"] for x in c.ledger] == ["TIMEOUT", "TRANSPORT_ERROR"]


def test_non_json_response_stops():
    with pytest.raises(ApiStop) as e:
        make_client(FakeSession(Resp(200, bad_json=True))).documents("q")
    assert e.value.kind == "NON_JSON"


def test_api_key_is_sent_in_header_only_and_never_written(tmp_path):
    s = FakeSession(Resp(payload={"hits": [], "metadata": {"total": 0}}))
    c = make_client(s, raw_dir=tmp_path / "raw", ledger_sink=lambda e: None)
    c.documents("q", faculty="A B")
    assert s.headers["X-ApiKey"] == "TEST-KEY" and "key" not in str(s.calls[0]).lower()
    assert all("TEST-KEY" not in f.read_text() for f in (tmp_path / "raw").iterdir())
    assert "TEST-KEY" not in json.dumps(c.ledger)


def test_missing_key_refused():
    with pytest.raises(ApiStop):
        ClarivateClient("", session=FakeSession())


# ---- ledger preservation ----
def test_ledger_history_preserved_and_new_requests_appended(tmp_path):
    out = seed_output(tmp_path); path = out / "clarivate_request_ledger.csv"
    before = read_ledger(path); assert len(before) == 35 and max_request_number(path) == 35
    s = FakeSession(Resp(payload={"hits": [], "metadata": {"total": 0}}))
    c = make_client(s, ledger_sink=lambda e: append_ledger_rows(path, [e]), start_request_number=35, run_id="T1")
    c.documents("AI=(X-1111-2020)", faculty="F")
    after = read_ledger(path)
    assert len(after) == 36 and c.calls == 1                       # current run 1, historical 36
    for old, new in zip(before, after[:35]):
        assert all(new[k] == v for k, v in old.items())             # historical rows byte-for-byte equal
    assert after[35]["request_number"] == "36" and after[35]["run_id"] == "T1"
    assert all(col in after[0] for col in LEDGER_COLUMNS)


def test_ledger_second_append_keeps_header_and_rows(tmp_path):
    p = tmp_path / "l.csv"
    append_ledger_rows(p, [{"request_number": 1}]); append_ledger_rows(p, [{"request_number": 2}])
    assert [r["request_number"] for r in read_ledger(p)] == ["1", "2"]


# ---- pagination / interrupted searches ----
ROW = {"Name_of_Faculty": "Dr. Ms. Kalpana Sunil Thakre", "Web_of_Science_ID": "Q-9333-2016", "ORCID_ID": "0000-0002-8830-9509"}


def test_complete_search_with_fixture():
    c = make_client(FakeSession(Resp(payload=KALPANA)))
    hits, att, stop = agent.fetch_query(c, ROW, "AI=(Q-9333-2016)", "WOS_RESEARCHER_ID", 50, 5)
    assert stop is None and att["pagination_status"] == "COMPLETE" and len(hits) == 11


def test_interrupted_on_first_page():
    c = make_client(FakeSession(Resp(429)))
    hits, att, stop = agent.fetch_query(c, ROW, "q", "WOS_RESEARCHER_ID", 50, 5)
    assert att["pagination_status"] == "REQUEST_INTERRUPTED" and stop.kind == "HTTP_429" and hits == []


def test_interrupted_midway_keeps_fetched_pages_and_is_not_complete():
    page = {"hits": KALPANA["hits"][:2], "metadata": {"total": 5}}
    c = make_client(FakeSession(Resp(payload=page), Resp(500)))
    hits, att, stop = agent.fetch_query(c, ROW, "q", "WOS_RESEARCHER_ID", 2, 5)
    assert att["pagination_status"] == "REQUEST_INTERRUPTED" and len(hits) == 2 and att["pages_fetched"] == 1
    assert agent.overall_status([att]) == "REQUEST_INTERRUPTED"


def test_max_pages_gives_partial_pagination():
    page = {"hits": KALPANA["hits"][:2], "metadata": {"total": 9}}
    c = make_client(FakeSession(Resp(payload=page)))
    _, att, _ = agent.fetch_query(c, ROW, "q", "WOS_RESEARCHER_ID", 2, 1)
    assert att["pagination_status"] == "PARTIAL_PAGINATION"


def test_unrecognized_response_is_interrupted():
    c = make_client(FakeSession(Resp(payload={"hits": "oops"})))
    _, att, stop = agent.fetch_query(c, ROW, "q", "WOS_RESEARCHER_ID", 50, 5)
    assert agent.overall_status([att]) == "REQUEST_INTERRUPTED" and stop is not None


def test_interrupted_counts_as_incomplete_pagination_in_summary():
    audit = [{"faculty_name": "a", "pagination_status": "COMPLETE", "search_mode": "X", "records_returned": 1},
             {"faculty_name": "b", "pagination_status": "REQUEST_INTERRUPTED", "search_mode": "X", "records_returned": 0},
             {"faculty_name": "c", "pagination_status": "PARTIAL_PAGINATION", "search_mode": "X", "records_returned": 2},
             {"faculty_name": "d", "pagination_status": "NOT_QUERIED", "search_mode": "NOT_SEARCHABLE_WITH_CURRENT_CONFIGURATION", "records_returned": 0},
             {"faculty_name": "e", "pagination_status": "NOT_QUERIED", "search_mode": "WOS_RESEARCHER_ID", "records_returned": 0}]
    s = summarize_audit(audit, list("abcde"))
    assert s["faculty_incomplete_pagination"] == 2 and s["faculty_request_interrupted"] == 1 and s["audit_reconciled"]
    matrix, report = matrix_and_report([{"Name_of_Faculty": "b", "Web_of_Science_ID": "Q-9333-2016"}], [audit[1]])
    assert matrix[0]["Test_Status"] == "PARTIAL"


def test_zero_request_interruption_is_normalized_to_not_queried():
    record = {"faculty_name":"Budget Blocked", "pagination_status":"REQUEST_INTERRUPTED",
              "identity_status":"SEARCH_INCONCLUSIVE", "request_count":0, "pages_fetched":0,
              "search_attempts":0, "error":"Local safety budget reached (35 API requests)."}
    fixed = agent.normalize_audit_status(record)
    assert fixed["pagination_status"] == "NOT_QUERIED"
    assert fixed["identity_status"] == "NOT_QUERIED"
    assert fixed["identifier_discovery_status"] == "NOT_EVALUATED"
    assert fixed["discovered_wos_researcher_id"] == "NA"
    assert fixed["error"] == record["error"]


# ---- full pipeline on a copy of the real outputs ----
def test_reconcile_gives_one_audit_record_per_faculty_and_preserves_data(tmp_path):
    out = seed_output(tmp_path); rows = master_rows()
    orig_pubs = list(csv.DictReader((out / "clarivate_faculty_publications.csv").open(encoding="utf-8-sig")))
    orig_ledger = read_ledger(out / "clarivate_request_ledger.csv")
    s = agent.reconcile_existing(rows, out)
    audit = list(csv.DictReader((out / "clarivate_run_audit.csv").open(encoding="utf-8-sig")))
    names = [r["Name_of_Faculty"] for r in rows]
    assert [a["faculty_name"] for a in audit] == names and len(audit) == 36 == len(set(names))
    assert s["audit_reconciled"] and s["faculty_audit_records"] == 36
    assert s["faculty_complete"] + s["faculty_incomplete_pagination"] + s["faculty_not_searchable"] + s["faculty_not_queried_budget_or_stop"] == 36
    # Kalyani had zero HTTP requests: this was budget-blocked before start,
    # not an API interruption. The 8 unqueried faculty must reconcile together.
    assert s["faculty_request_interrupted"] == 0 and s["faculty_incomplete_pagination"] == 0
    assert s["faculty_not_queried_budget_or_stop"] == 8 and s["faculty_queried"] == 24
    new_pubs = list(csv.DictReader((out / "clarivate_faculty_publications.csv").open(encoding="utf-8-sig")))
    assert new_pubs == orig_pubs and len(new_pubs) == 62
    assert read_ledger(out / "clarivate_request_ledger.csv") == orig_ledger and len(orig_ledger) == 35
    assert s["current_run_api_request_count"] == 0 and s["historical_ledger_request_count"] == 35
    summ = json.loads((out / "clarivate_run_summary.json").read_text(encoding="utf-8"))
    assert summ["faculty_validation"]["api_requests_historical_ledger"] == 35
    assert summ["faculty_validation"]["faculty_tested"] == 24
    assert summ["faculty_validation"]["faculty_not_tested"] == 8
    assert summ["faculty_validation"]["faculty_not_searchable"] == 4
    assert summ["faculty_validation"]["faculty_tested"] + summ["faculty_validation"]["faculty_not_tested"] + summ["faculty_validation"]["faculty_not_searchable"] == 36
    assert len(summ["faculty_audit"]) == 36 and summ["publication_count"] == 62
    kalyani = next(x for x in summ["faculty_audit"] if x["faculty_name"] == "Ms. Kalyani Ghuge")
    assert kalyani["pagination_status"] == "NOT_QUERIED" and kalyani["request_count"] == "0"
    profiles = list(csv.DictReader((out / "clarivate_faculty_profiles.csv").open(encoding="utf-8-sig")))
    kalyani_profile = next(x for x in profiles if x["faculty_name"] == "Ms. Kalyani Ghuge")
    assert kalyani_profile["profile_status"] == "NOT_QUERIED"


def test_excel_matches_csv(tmp_path):
    from openpyxl import load_workbook
    out = seed_output(tmp_path); agent.reconcile_existing(master_rows(), out)
    wb = load_workbook(out / "clarivate_mmcoe_profile_data.xlsx")
    for sheet, f in [("Faculty Profiles", "clarivate_faculty_profiles.csv"), ("Publications", "clarivate_faculty_publications.csv"),
                     ("Run Audit", "clarivate_run_audit.csv")]:
        assert wb[sheet].max_row - 1 == len(list(csv.DictReader((out / f).open(encoding="utf-8-sig"))))


def test_run_agent_resume_skips_complete_and_stops_safely_on_429(tmp_path):
    out = seed_output(tmp_path); rows = master_rows()
    pubs_before = list(csv.DictReader((out / "clarivate_faculty_publications.csv").open(encoding="utf-8-sig")))
    path = out / "clarivate_request_ledger.csv"
    s = FakeSession(Resp(429, headers={"Retry-After": "60"}), Resp(payload={"hits": []}))
    c = make_client(s, budget=10, ledger_sink=lambda e: append_ledger_rows(path, [e]), start_request_number=35, run_id="T2")
    summ = agent.run_agent(rows, c, out, run_id="T2")
    assert len(s.calls) == 1                                       # 24 COMPLETE skipped; first pending hit 429; run stopped
    assert summ["current_run_api_request_count"] == 1 and summ["historical_ledger_request_count"] == 36
    assert summ["faculty_audit_records"] == 36 and summ["audit_reconciled"]
    pubs_after = list(csv.DictReader((out / "clarivate_faculty_publications.csv").open(encoding="utf-8-sig")))
    assert pubs_after == pubs_before                               # nothing lost or duplicated
    assert len(read_ledger(path)) == 36


def test_rerun_with_fixture_adds_no_duplicate_publications(tmp_path):
    out = tmp_path / "output"; out.mkdir(); rows = master_rows()[:1]
    r1 = agent.run_agent(rows, make_client(FakeSession(Resp(payload=KALPANA))), out, force=True)
    r2 = agent.run_agent(rows, make_client(FakeSession(Resp(payload=KALPANA))), out, force=True)
    assert r1["publication_count"] == r2["publication_count"] == 11


def test_orcid_only_results_stay_review_and_candidate_not_verified(tmp_path):
    out = tmp_path / "output"; out.mkdir()
    row = {"Sr_No": "9", "Name_of_Faculty": "Dr. Ms. Aarti Amod Agarkar", "Web_of_Science_ID": "", "ORCID_ID": "0000-0002-0756-0487"}
    summ = agent.run_agent([row], make_client(FakeSession(Resp(payload=AARTI))), out)
    pubs = list(csv.DictReader((out / "clarivate_faculty_publications.csv").open(encoding="utf-8-sig")))
    assert pubs and all(p["verification_status"] == "REVIEW" for p in pubs)
    disc = list(csv.DictReader((out / "clarivate_discovered_identifiers.csv").open(encoding="utf-8-sig")))
    assert len(disc) == 1 and disc[0]["discovery_status"] == "CANDIDATE_DISCOVERED_IDENTIFIER"


def test_unavailable_metrics_are_NA(tmp_path):
    out = tmp_path / "output"; out.mkdir()
    agent.run_agent(master_rows()[:1], make_client(FakeSession(Resp(payload=KALPANA))), out)
    p = list(csv.DictReader((out / "clarivate_faculty_profiles.csv").open(encoding="utf-8-sig")))[0]
    assert all(p[k] == "NA" for k in ["citations", "h_index_all", "i10_index_all", "citations_since_year"])


def test_faculty_master_never_modified(tmp_path):
    f = ROOT / "data/faculty_master.csv"; before = f.read_bytes()
    out = tmp_path / "output"; out.mkdir()
    agent.run_agent(master_rows()[:1], make_client(FakeSession(Resp(payload=KALPANA))), out)
    assert f.read_bytes() == before


def test_incremental_merge_updates_existing_metadata_without_duplicates():
    existing = [{"faculty_name":"Faculty A", "paper_title":"A Paper", "year":"2025",
                "doi":"10.1234/ABC", "wos_accession_number":"WOS:0001",
                "authors":"Author A", "cited_by":"NA", "verification_status":"VERIFIED",
                "status":"VERIFIED"}]
    fresh = [{"faculty_name":"Faculty A", "paper_title":"A Paper Updated", "year":"2025",
              "doi":"10.1234/abc", "wos_accession_number":"WOS:0001",
              "authors":"Author A; Author B", "cited_by":"4", "verification_status":"REVIEW",
              "status":"REVIEW"},
             {"faculty_name":"Faculty A", "paper_title":"New Paper", "year":"2026",
              "doi":"10.9999/new", "wos_accession_number":"WOS:0002", "authors":"Author A"}]
    merged = agent.merge_publications(existing, fresh)
    assert len(merged) == 2
    assert merged[0]["authors"] == "Author A; Author B"
    assert merged[0]["cited_by"] == "4"
    assert merged[0]["verification_status"] == "VERIFIED"
    assert merged[1]["wos_accession_number"] == "WOS:0002"


def test_incremental_mode_requeries_previously_complete_faculty(tmp_path):
    out = tmp_path / "output"; out.mkdir()
    rows = master_rows()[:1]
    first = agent.run_agent(rows, make_client(FakeSession(Resp(payload=KALPANA))), out, run_id="FIRST")
    assert first["publication_count"] == 11
    second = agent.run_agent(rows, make_client(FakeSession(Resp(payload=KALPANA))), out,
                             force=True, run_id="REFRESH", incremental=True)
    assert second["publication_count"] == 11
    audit = list(csv.DictReader((out / "clarivate_run_audit.csv").open(encoding="utf-8-sig")))[0]
    assert audit["last_successful_scan_at"] != "NA"
    assert audit["last_run_id"] == "REFRESH"
