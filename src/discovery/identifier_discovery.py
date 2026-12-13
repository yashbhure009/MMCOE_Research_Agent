from src.processing.normalization import normalized

EXISTING_MASTER_IDENTIFIER = "EXISTING_MASTER_IDENTIFIER"
CANDIDATE_DISCOVERED_IDENTIFIER = "CANDIDATE_DISCOVERED_IDENTIFIER"
INDEPENDENTLY_VERIFIED_IDENTIFIER = "INDEPENDENTLY_VERIFIED_IDENTIFIER"
CONFLICTING_IDENTIFIER = "CONFLICTING_IDENTIFIER"
MISSING_IDENTIFIER = "MISSING_IDENTIFIER"
INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"

def classify_identifier(candidate_ids, master_identifiers=(), independently_verified=False):
    """Classify distinct author-level IDs; repeated papers are evidence, not independence."""
    candidates = [x for x in candidate_ids if x.get("identifier") not in (None, "", "NA")]
    if not candidates:
        return {"classification": MISSING_IDENTIFIER, "candidate": "NA", "identifiers": [], "evidence_count": 0, "conflict_count": 0}
    distinct = {normalized(x["identifier"]): x["identifier"] for x in candidates}
    if len(distinct) > 1:
        return {"classification": CONFLICTING_IDENTIFIER, "candidate": "NA", "identifiers": sorted(distinct.values()), "evidence_count": len(candidates), "conflict_count": len(distinct)-1}
    identifier = next(iter(distinct.values()))
    masters = {normalized(x) for x in master_identifiers if x not in (None, "", "NA")}
    if normalized(identifier) in masters:
        status = EXISTING_MASTER_IDENTIFIER
    elif independently_verified:
        status = INDEPENDENTLY_VERIFIED_IDENTIFIER
    elif any(x.get("name_match") in {"EXACT_MATCH", "STRONG_MATCH"} for x in candidates):
        status = CANDIDATE_DISCOVERED_IDENTIFIER
    else:
        status = INSUFFICIENT_EVIDENCE
    return {"classification": status, "candidate": identifier, "identifiers": [identifier], "evidence_count": len(candidates), "conflict_count": 0}
