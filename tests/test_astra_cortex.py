import unittest
import astra_cortex as c

class CortexTests(unittest.TestCase):
    def test_hits_survive_newer_neighbors(self):
        hit={"id":1,"created_at":1}
        self.assertIn(hit,c.select_evidence([hit],[{"id":i,"created_at":i} for i in range(2,20)],3))
    def test_order_and_dedup(self):
        a={"id":1,"created_at":1}
        b={"id":2,"created_at":2}
        self.assertEqual(c.select_evidence([a],[a,b],2),[a,b])
    def test_relevant_notes_only(self):
        a={"topic":"покер","note":"игра","updated_at":1}
        b={"topic":"погода","note":"дождь","updated_at":2}
        self.assertEqual(c.rank_notes([a,b],"расскажи про покер"),[a])
        self.assertEqual(c.rank_notes([a,b],"привет"),[])
    def test_search_variants(self):
        self.assertIn("покер",c.search_variants("вспомни покер вчера"))
    def test_adaptive_budget(self):
        self.assertGreater(c.archive_limit("подробный анализ",False,None),c.archive_limit("привет",False,None))
