from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pageflow_external_staging_e2e as e2e


class PageFlowExternalStagingE2ETest(unittest.TestCase):
    def test_pageflow_requires_exact_https_host(self):
        self.assertEqual(
            e2e.validate_https_url(
                "https://cv-homebuilder-stg.example.herokuapp.com/",
                exact_host="cv-homebuilder-stg.example.herokuapp.com",
            ),
            "https://cv-homebuilder-stg.example.herokuapp.com",
        )
        with self.assertRaises(RuntimeError):
            e2e.validate_https_url(
                "https://cv-homebuilder.example.herokuapp.com",
                exact_host="cv-homebuilder-stg.example.herokuapp.com",
            )

    def test_pageflow_rejects_credentials_query_and_http(self):
        for value in (
            "http://cv-homebuilder-stg.example.herokuapp.com",
            "https://user:pass@cv-homebuilder-stg.example.herokuapp.com",
            "https://cv-homebuilder-stg.example.herokuapp.com/?token=x",
        ):
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                e2e.validate_https_url(value, exact_host="cv-homebuilder-stg.example.herokuapp.com")

    def test_temporary_receiver_is_trycloudflare_only(self):
        self.assertEqual(
            e2e.validate_https_url(
                "https://synthetic-wave39.trycloudflare.com",
                host_suffix=".trycloudflare.com",
            ),
            "https://synthetic-wave39.trycloudflare.com",
        )
        with self.assertRaises(RuntimeError):
            e2e.validate_https_url("https://example.com", host_suffix=".trycloudflare.com")

    def test_operator_readback_is_loopback_only(self):
        self.assertEqual(e2e.validate_loopback_url("http://127.0.0.1:8792/"), "http://127.0.0.1:8792")
        for value in ("http://localhost:8792", "https://127.0.0.1:8792", "http://0.0.0.0:8792"):
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                e2e.validate_loopback_url(value)

    def test_synthetic_payload_uses_reserved_invalid_domain(self):
        payload = e2e.browser_payload("challenge", "20260809010101")
        self.assertTrue(payload["contact_email"].endswith("@example.invalid"))
        self.assertTrue(all(payload[key] is True for key in (
            "agree_terms",
            "agree_privacy",
            "agree_tokushoho",
            "agree_no_sensitive_info",
            "agree_scope_review",
            "agree_final_confirmation",
        )))

    def test_evidence_path_must_be_controlled(self):
        safe = Path(tempfile.gettempdir()) / "PageFlowAI-External-Staging-Wave39-Evidence" / "result.json"
        self.assertEqual(e2e.controlled_path(str(safe)), safe.resolve())
        with self.assertRaises(RuntimeError):
            e2e.controlled_path(str(Path(tempfile.gettempdir()) / "result.json"))


if __name__ == "__main__":
    unittest.main()
