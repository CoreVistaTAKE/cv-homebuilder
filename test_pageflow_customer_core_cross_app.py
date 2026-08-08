from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from urllib.parse import urlparse

import pageflow_sales_intake as intake


DELIVERY_SECRET = "pageflow-cross-app-delivery-test-secret-20260808"


class FlaskResponseAdapter:
    def __init__(self, response):
        self.response = response
        self.status = response.status_code

    def getcode(self):
        return self.status

    def read(self, limit: int):
        return self.response.get_data()[:limit]


class PageFlowCustomerCoreCrossAppTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        candidate = str(os.getenv("PAGEFLOW_CUSTOMER_CORE_CANDIDATE") or "").strip()
        if not candidate:
            raise unittest.SkipTest("PAGEFLOW_CUSTOMER_CORE_CANDIDATE is not set")
        candidate_path = Path(candidate).resolve()
        if not (candidate_path / "server.py").is_file():
            raise RuntimeError("Customer Core candidate is invalid")
        cls.db_path = Path(tempfile.gettempdir()) / f"pageflow_cross_app_{uuid.uuid4().hex}.sqlite3"
        os.environ["CUSTOMER_CORE_DB"] = str(cls.db_path)
        os.environ["CUSTOMER_CORE_SESSION_SECRET_VALUE"] = "pageflow-cross-app-session-secret"
        os.environ["CUSTOMER_CORE_PAGEFLOW_PUBLIC_INTAKE_SECRET"] = DELIVERY_SECRET
        sys.path.insert(0, str(candidate_path))
        import server  # noqa: PLC0415

        cls.server = server
        cls.server.init_db()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.db_path.unlink(missing_ok=True)
        except Exception:
            pass

    def test_exact_signed_payload_reaches_capture_only_customer_core(self):
        normalized = intake.normalize_browser_application({
            "company_name": "合成PageFlow Cross-App法人",
            "contact_name": "合成連携担当者",
            "contact_email": "pageflow-cross-app@example.jp",
            "project_scope": "company_and_recruitment",
            "request_summary": "企業サイトと採用ページの制作範囲、公開手順、運用方法について相談したい。",
            "desired_launch_on": "2026-10-01",
            "website": "",
            **{key: True for key in intake.REQUIRED_CONFIRMATIONS},
        })
        payload = intake.build_customer_core_payload(
            normalized,
            source_application_id=f"pfai_{uuid.uuid4().hex}",
            consented_at="2026-08-08T23:45:00+09:00",
        )
        side_effect_tables = ("customers", "contracts", "sales_records", "messages", "drafts", "payment_profiles")
        before = {
            table: self.server.db_one(f"select count(*) as count from {table}")["count"]
            for table in side_effect_tables
        }

        def opener(request, timeout):
            self.assertGreater(float(timeout), 0)
            parsed = urlparse(request.full_url)
            response = self.server.app.test_client().post(
                parsed.path,
                data=request.data,
                headers=dict(request.header_items()),
            )
            return FlaskResponseAdapter(response)

        receipt = intake.deliver_to_customer_core(
            "http://127.0.0.1:8770/api/integrations/pageflowai/public-intake",
            DELIVERY_SECRET,
            payload,
            opener=opener,
            allow_local_http=True,
        )
        self.assertRegex(receipt["receipt_code"], r"^PFAI-[0-9a-f]{20}$")
        self.assertEqual(receipt["status"], "received_for_review")
        stored = self.server.db_one(
            "select * from pageflow_intake_cases where source_ref = ?",
            (payload["source_application_id"],),
        )
        self.assertEqual(stored["consent_evidence_hash"], payload["consent_evidence_hash"])
        self.assertEqual(
            {
                table: self.server.db_one(f"select count(*) as count from {table}")["count"]
                for table in side_effect_tables
            },
            before,
        )
        audit = self.server.db_one(
            "select details_json from audit_logs where action = 'pageflow.public_application_received' and target = ?",
            (receipt["receipt_code"],),
        )
        audit_text = str(audit["details_json"])
        self.assertNotIn(payload["contact_email"], audit_text)
        self.assertNotIn(payload["request_summary"], audit_text)

        replay = intake.deliver_to_customer_core(
            "http://127.0.0.1:8770/api/integrations/pageflowai/public-intake",
            DELIVERY_SECRET,
            payload,
            opener=opener,
            allow_local_http=True,
        )
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(replay["receipt_code"], receipt["receipt_code"])
        self.assertEqual(
            self.server.db_one(
                "select count(*) as count from pageflow_intake_cases where source_ref = ?",
                (payload["source_application_id"],),
            )["count"],
            1,
        )


if __name__ == "__main__":
    unittest.main()
