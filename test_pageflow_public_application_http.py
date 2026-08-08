from __future__ import annotations

import os
import json
import unittest
from pathlib import Path
from unittest.mock import patch


os.environ.setdefault("CVHB_HELP_MODE", "1")
os.environ["PAGEFLOWAI_PUBLIC_FORM_CHALLENGE_SECRET"] = "pageflow-public-form-http-test-secret-20260808"
os.environ["PAGEFLOWAI_PUBLIC_FORM_MIN_SECONDS"] = "0"

import main  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


def browser_payload(challenge_token: str) -> dict:
    return {
        "challenge_token": challenge_token,
        "company_name": "合成PageFlow HTTP確認法人",
        "contact_name": "合成HTTP担当者",
        "contact_email": "pageflow-http@example.jp",
        "project_scope": "company_and_recruitment",
        "request_summary": "企業サイトと採用ページの制作範囲、公開手順、運用方法について相談したい。",
        "desired_launch_on": "2026-10-01",
        "website": "",
        "agree_terms": True,
        "agree_privacy": True,
        "agree_tokushoho": True,
        "agree_no_sensitive_info": True,
        "agree_scope_review": True,
        "agree_final_confirmation": True,
    }


class PageFlowPublicApplicationHttpTest(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)

    def test_public_page_and_challenge_do_not_expose_delivery_secret(self):
        page = self.client.get("/pageflowai/apply")
        self.assertEqual(page.status_code, 200)
        self.assertIn("PageFlowAI 導入相談", page.text)
        self.assertIn("契約・課金・アカウント発行は始まりません", page.text)
        self.assertNotIn("PAGEFLOWAI_CUSTOMER_CORE_INTAKE_SECRET", page.text)
        challenge = self.client.get("/api/public/pageflowai/application-challenge")
        self.assertEqual(challenge.status_code, 200)
        self.assertTrue(challenge.json()["ok"])
        self.assertGreater(len(challenge.json()["challenge_token"]), 100)
        self.assertEqual(challenge.headers.get("cache-control"), "no-store")
        source = (Path(__file__).resolve().parent / "main.py").read_text(encoding="utf-8")
        self.assertIn('navigate_to("/pageflowai/apply")', source)
        self.assertIn("導入相談（契約・課金は開始しません）", source)

    def test_signed_outbox_journey_returns_customer_core_receipt_without_side_effects(self):
        token = self.client.get("/api/public/pageflowai/application-challenge").json()["challenge_token"]
        state = {}

        def outbox_row(outbox_id):
            return state.get(outbox_id)

        def queue(payload, payload_sha256, application_content_sha256):
            row = {
                "id": payload["source_application_id"],
                "payload_sha256": payload_sha256,
                "application_content_sha256": application_content_sha256,
                "status": "queued",
            }
            state[row["id"]] = row
            return row, True

        def deliver(_outbox_id):
            return {
                "receipt_code": "PFAI-0123456789abcdefabcd",
                "status": "received_for_review",
                "retention_until": "2026-11-06",
                "idempotent_replay": False,
            }

        original_build = main.build_pageflow_customer_core_payload
        consent_times = iter(("2026-08-08T23:59:59+09:00", "2026-08-09T00:00:01+09:00", "2026-08-09T00:00:02+09:00"))

        def build_with_advancing_clock(normalized, *, source_application_id):
            return original_build(
                normalized,
                source_application_id=source_application_id,
                consented_at=next(consent_times),
            )

        with (
            patch.object(main, "_pageflow_outbox_row", side_effect=outbox_row),
            patch.object(main, "_pageflow_rate_increment", return_value=1),
            patch.object(main, "_pageflow_queue_application", side_effect=queue),
            patch.object(main, "_pageflow_attempt_outbox_delivery", side_effect=deliver),
            patch.object(main, "build_pageflow_customer_core_payload", side_effect=build_with_advancing_clock),
        ):
            response = self.client.post("/api/public/pageflowai/applications", json=browser_payload(token))
            self.assertEqual(response.status_code, 200, response.text)
            body = response.json()
            self.assertEqual(body["receipt_code"], "PFAI-0123456789abcdefabcd")
            for key in (
                "customer_created",
                "contract_started",
                "payment_started",
                "credential_issued",
                "email_sent",
                "publication_started",
            ):
                self.assertIs(body[key], False)
            self.assertEqual(len(state), 1)

            replay = self.client.post("/api/public/pageflowai/applications", json=browser_payload(token))
            self.assertEqual(replay.status_code, 200)
            self.assertTrue(replay.json()["idempotent_replay"])
            self.assertEqual(len(state), 1)

            changed = browser_payload(token)
            changed["request_summary"] = "同じ受付番号で別の制作内容へ変更する競合送信を確認する。"
            conflict = self.client.post("/api/public/pageflowai/applications", json=changed)
            self.assertEqual(conflict.status_code, 409)

    def test_validation_and_worker_auth_fail_closed_before_delivery(self):
        token = self.client.get("/api/public/pageflowai/application-challenge").json()["challenge_token"]
        invalid = browser_payload(token)
        invalid["agree_privacy"] = False
        with patch.object(main, "_pageflow_outbox_row", return_value=None):
            response = self.client.post("/api/public/pageflowai/applications", json=invalid)
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("pageflow-http@example.jp", response.text)

        worker = self.client.post(
            "/api/internal/pageflowai/application-outbox/drain",
            headers={"X-PageFlowAI-Worker-Token": "wrong"},
        )
        self.assertEqual(worker.status_code, 403)

    def test_eighth_delivery_failure_stops_automatic_retry(self):
        statements = []
        row = {
            "id": "pfai_0123456789abcdef0123456789abcdef",
            "status": "retry_wait",
            "attempt_count": 7,
            "payload_json": json.dumps({"source_application_id": "pfai_0123456789abcdef0123456789abcdef"}),
            "payload_deleted_at": None,
        }
        with (
            patch.dict(os.environ, {
                "PAGEFLOWAI_CUSTOMER_CORE_INTAKE_DELIVERY_ENABLED": "1",
                "PAGEFLOWAI_CUSTOMER_CORE_INTAKE_URL": "https://customer-core.example/api/integrations/pageflowai/public-intake",
                "PAGEFLOWAI_CUSTOMER_CORE_INTAKE_SECRET": "pageflow-main-delivery-test-secret-20260808",
                "PAGEFLOWAI_CUSTOMER_CORE_ALLOWED_HOSTS": "customer-core.example",
            }),
            patch.object(main, "_pageflow_outbox_row", return_value=row),
            patch.object(main, "deliver_pageflow_application", side_effect=main.PageFlowDeliveryError("synthetic_failure")),
            patch.object(main, "db_execute", side_effect=lambda sql, params=None: statements.append((sql, params))),
            patch.object(main, "safe_log_action"),
        ):
            with self.assertRaises(main.PageFlowDeliveryError):
                main._pageflow_attempt_outbox_delivery(row["id"])
        self.assertEqual(len(statements), 1)
        self.assertIn("status = 'manual_review'", statements[0][0])
        self.assertEqual(statements[0][1][0], 8)


if __name__ == "__main__":
    unittest.main()
