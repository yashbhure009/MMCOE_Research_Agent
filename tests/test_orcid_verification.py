import importlib.util, json, unittest
from pathlib import Path
ROOT=Path(__file__).parents[1]
spec=importlib.util.spec_from_file_location("agent",ROOT/"main.py"); agent=importlib.util.module_from_spec(spec); spec.loader.exec_module(agent)
class OrcidTests(unittest.TestCase):
 def test_orcid_results_remain_review(self):
  hits=json.loads((ROOT/"data/fixtures/aarti_orcid_response.json").read_text())["response"]["hits"]
  row={"Name_of_Faculty":"Dr. Ms. Aarti Amod Agarkar","Web_of_Science_ID":"","ORCID_ID":"0000-0002-0756-0487"}
  pubs=[agent.extract_pub(h,row,"AI=(0000-0002-0756-0487)","ORCID") for h in hits]
  self.assertEqual(len(pubs),13); self.assertTrue(all(p["verification_status"]=="REVIEW" for p in pubs))
