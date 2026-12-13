from pathlib import Path
from src.discovery.identifier_discovery import classify_identifier
from src.processing.normalization import clean

def test_expected_package_layout_exists():
    root=Path(__file__).parents[1]
    for path in ["src/api/clarivate_client.py", "src/processing/normalization.py", "src/matching/faculty_matcher.py", "src/discovery/identifier_discovery.py", "src/exporters/csv_exporter.py"]:
        assert (root/path).is_file()

def test_repeated_evidence_is_candidate_not_independent_verification():
    value=classify_identifier([{"identifier":"W-5372-2019", "name_match":"STRONG_MATCH"} for _ in range(13)])
    assert value["classification"] == "CANDIDATE_DISCOVERED_IDENTIFIER"
    assert value["evidence_count"] == 13

def test_missing_values_are_stable():
    assert clean(None) == clean("") == "NA"
