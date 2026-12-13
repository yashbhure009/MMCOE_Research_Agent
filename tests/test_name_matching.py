import importlib.util, unittest
from pathlib import Path
ROOT=Path(__file__).parents[1]
spec=importlib.util.spec_from_file_location("agent",ROOT/"main.py"); agent=importlib.util.module_from_spec(spec); spec.loader.exec_module(agent)
class NameMatchingTests(unittest.TestCase):
 def test_variations(self):
  name="Dr. Ms. Aarti Amod Agarkar"
  self.assertEqual(agent.compare_author_name(name,"Agarkar, Aarti Amod"),"EXACT_MATCH")
  self.assertEqual(agent.compare_author_name(name,"Agarkar, Aarti"),"STRONG_MATCH")
  self.assertEqual(agent.compare_author_name(name,"Amod Agarkar, Aarti"),"EXACT_MATCH")
 def test_surname_only_is_not_verified(self): self.assertEqual(agent.compare_author_name("Dr Aarti Agarkar","Agarkar"),"NO_MATCH")
