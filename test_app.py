import unittest
from unittest.mock import patch
import app

class CheckerTests(unittest.TestCase):
    def test_normalization(self):
        self.assertEqual(app.normalize(" North Wood-Studio "), ("North Wood-Studio", "northwoodstudio", "north-wood-studio"))
    def test_validation(self):
        self.assertFalse(app.valid_handle("../foo", "instagram"))
        self.assertFalse(app.valid_domain("-bad"))
        self.assertTrue(app.valid_domain("north-wood"))
        self.assertFalse(app.valid_domain("ab--cd"))
        self.assertTrue(app.valid_handle("north.wood", "facebook"))
        self.assertFalse(app.valid_handle("north_wood", "facebook"))
        self.assertFalse(app.valid_handle("abc", "facebook"))
        self.assertTrue(app.valid_handle("north_wood", "pinterest"))
        self.assertFalse(app.valid_handle("北", "pinterest"))
    def test_social_block(self):
        status, _ = app.classify_social("instagram", "northwood", 429, "https://www.instagram.com/northwood/", "")
        self.assertEqual(status, "unknown")
    def test_generic_page_is_unknown(self):
        status, _ = app.classify_social("facebook", "northwood", 200, "https://www.facebook.com/northwood", "<title>Log in</title>")
        self.assertEqual(status, "unknown")
    def test_profile_metadata(self):
        body = '<title>northwood</title><link rel="canonical" href="https://www.instagram.com/northwood/"><meta property="og:type" content="profile">'
        self.assertEqual(app.classify_social("instagram", "northwood", 200, "https://www.instagram.com/northwood/", body)[0], "found")
    def test_missing_is_tentative(self):
        self.assertEqual(app.classify_social("pinterest", "northwood", 404, "https://www.pinterest.com/northwood/", "")[0], "missing")
    @patch("app.fetch")
    def test_com_registry(self, fetch):
        fetch.return_value = (200, "", '{"ldhName":"NORTHWOOD.COM"}')
        self.assertEqual(app.domain_check("northwood", "com")["status"], "found")
        fetch.return_value = (404, "", "")
        self.assertEqual(app.domain_check("northwood", "com")["status"], "missing")
    @patch("app.dns_check", return_value=False)
    def test_ee_no_dns_is_unknown(self, _):
        self.assertEqual(app.domain_check("northwood", "ee")["status"], "unknown")
    @patch("app.social_check")
    def test_batch(self, check):
        check.return_value = app.result("unknown", "test", "")
        row = app.check_name("North Wood", ["instagram", "facebook"])
        self.assertEqual(row["handle"], "northwood")
        self.assertEqual(set(row["results"]), {"instagram", "facebook"})

if __name__ == "__main__":
    unittest.main()
