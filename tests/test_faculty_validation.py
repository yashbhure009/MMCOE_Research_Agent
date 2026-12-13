import csv
from pathlib import Path
from src.validation.faculty_validation import classify_faculty, matrix_and_report

ROOT=Path(__file__).parents[1]

def rows():
    with (ROOT / "data/faculty_master.csv").open(encoding="utf-8-sig",newline="") as handle:
        return list(csv.DictReader(handle))

def test_all_36_faculty_are_represented_once():
    master=rows(); matrix, report=matrix_and_report(master)
    assert len(master)==36
    assert len(matrix)==36
    assert len({x["Faculty_Name"] for x in matrix})==36
    assert report["total_faculty_in_master"]==36

def test_actual_master_identifier_categories_and_supported_methods():
    matrix, report=matrix_and_report(rows())
    assert report["faculty_with_wos_ids"]==30
    assert report["faculty_with_orcids"]==32
    assert report["faculty_with_scopus_ids"]==16
    assert report["faculty_with_vidwan_ids"]==32
    assert report["faculty_without_identifiers"]==4
    assert sum(x["Supported_Search_Method"]=="WOS_RESEARCHER_ID_SEARCH" for x in matrix)==30
    assert sum(x["Supported_Search_Method"]=="ORCID_SEARCH" for x in matrix)==2
    assert sum(x["Test_Status"]=="NOT_SEARCHABLE_WITH_CURRENT_CONFIGURATION" for x in matrix)==4

def test_scopus_and_vidwan_are_never_usable_wos_queries():
    result=classify_faculty({"Name_of_Faculty":"Example","Scopus_ID":"123","Vidwan_ID":"456"})
    assert result["Supported_Search_Method"]=="UNSUPPORTED_IDENTIFIER_ONLY"
    assert "SCOPUS_ID" in result["Identifier_Category"]
    assert "VIDWAN_ID" in result["Identifier_Category"]
