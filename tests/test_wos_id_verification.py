import importlib.util, json, unittest
from pathlib import Path
ROOT=Path(__file__).parents[1]
spec=importlib.util.spec_from_file_location("agent",ROOT/"main.py"); agent=importlib.util.module_from_spec(spec); spec.loader.exec_module(agent)
class WosTests(unittest.TestCase):
 def test_kalpana_fixture(self):
  data=json.loads((ROOT/"data/fixtures/kalpana_wos_response.json").read_text())["response"]
  row={"Name_of_Faculty":"Dr. Ms. Kalpana Sunil Thakre","Web_of_Science_ID":"Q-9333-2016","ORCID_ID":"0000-0002-8830-9509"}
  pubs=[agent.extract_pub(h,row,"AI=(Q-9333-2016)","WOS_RESEARCHER_ID") for h in data["hits"]]
  self.assertEqual(len(pubs),11); self.assertTrue(all(p["year"]!="NA" for p in pubs))
  self.assertEqual(sum(p["verification_status"]=="VERIFIED" for p in pubs),8)
  self.assertEqual(sum(p["verification_status"]=="REVIEW" for p in pubs),3)
