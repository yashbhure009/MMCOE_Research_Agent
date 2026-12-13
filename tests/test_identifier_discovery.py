import importlib.util, json, unittest
from pathlib import Path
ROOT=Path(__file__).parents[1]
spec=importlib.util.spec_from_file_location("agent",ROOT/"main.py"); agent=importlib.util.module_from_spec(spec); spec.loader.exec_module(agent)
class DiscoveryTests(unittest.TestCase):
 def test_aarti_candidate_has_13_records(self):
  data=json.loads((ROOT/"data/fixtures/aarti_orcid_response.json").read_text())["response"]
  records=[]
  for hit in data["hits"]:
   for author in agent.collect_author_data(hit):
    author["name_match"]=agent.compare_author_name("Dr. Ms. Aarti Amod Agarkar",author["author_name"]); records.append(author)
  found=agent.discover_author_identifiers(records)
  self.assertEqual((found["candidate"],found["status"],found["evidence_count"]),("W-5372-2019","CANDIDATE_DISCOVERED_IDENTIFIER",13))
 def test_multiple_ids_conflict(self):
  result=agent.validate_discovered_identifier([{"identifier":"A-1","name_match":"STRONG_MATCH"},{"identifier":"B-2","name_match":"STRONG_MATCH"}])
  self.assertEqual(result["status"],"CONFLICTING_IDENTIFIER")
 def test_existing_master_is_not_discovered(self):
  result=agent.validate_discovered_identifier([{"identifier":"Q-9333-2016","name_match":"STRONG_MATCH"}],["Q-9333-2016"])
  self.assertEqual(result["status"],"EXISTING_MASTER_IDENTIFIER")
 def test_missing_ids(self): self.assertEqual(agent.validate_discovered_identifier([])["status"],"MISSING_IDENTIFIER")
