import importlib
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch


os.environ.setdefault("CVHB_HELP_MODE", "1")
sys.path.insert(0, os.path.dirname(__file__))
main = importlib.import_module("main")


class _Headers(dict):
    def setdefault(self, key, value):
        return super().setdefault(key, value)


class TransportSecurityTest(unittest.TestCase):
    def test_direct_runtime_dependencies_are_pinned(self):
        requirements = os.path.join(os.path.dirname(__file__), "requirements.txt")
        with open(requirements, encoding="utf-8") as handle:
            entries = [line.strip() for line in handle if line.strip() and not line.startswith("#")]
        self.assertEqual(len(entries), 6)
        self.assertTrue(all("==" in entry for entry in entries))

    def test_https_is_required_on_heroku(self):
        with patch.dict(os.environ, {"DYNO": "web.1"}, clear=False):
            self.assertTrue(main._cvhb_https_required())

    def test_local_http_remains_available_without_force_flag(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(main._cvhb_https_required())

    def test_forwarded_https_is_detected(self):
        request = SimpleNamespace(headers={"x-forwarded-proto": "https"}, url=SimpleNamespace(scheme="http"))
        self.assertTrue(main._cvhb_request_is_https(request))

    def test_security_headers_include_hsts_only_for_https(self):
        https_response = SimpleNamespace(headers=_Headers())
        http_response = SimpleNamespace(headers=_Headers())
        main._cvhb_apply_security_headers(https_response, is_https=True)
        main._cvhb_apply_security_headers(http_response, is_https=False)

        self.assertIn("Strict-Transport-Security", https_response.headers)
        self.assertNotIn("Strict-Transport-Security", http_response.headers)
        self.assertEqual(https_response.headers["X-Frame-Options"], "DENY")
        self.assertIn("frame-ancestors 'none'", https_response.headers["Content-Security-Policy"])


if __name__ == "__main__":
    unittest.main()
