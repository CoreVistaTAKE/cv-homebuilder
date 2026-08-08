from __future__ import annotations

import hashlib
import hmac
import json
import unittest

import pageflow_sales_intake as intake


TEST_SECRET = "pageflow-public-form-challenge-test-secret-20260808"
DELIVERY_SECRET = "pageflow-customer-core-delivery-test-secret-20260808"


def safe_browser_payload() -> dict:
    return {
        "company_name": "合成PageFlow確認法人",
        "contact_name": "合成制作担当者",
        "contact_email": "pageflow-safe@example.jp",
        "project_scope": "company_and_recruitment",
        "request_summary": "企業サイトと採用ページの制作範囲、公開手順、運用方法について相談したい。",
        "desired_launch_on": "2026-10-01",
        "website": "",
        **{key: True for key in intake.REQUIRED_CONFIRMATIONS},
    }


class FakeResponse:
    status = 200

    def __init__(self, payload: dict):
        self.payload = payload

    def getcode(self):
        return self.status

    def read(self, _limit: int):
        return json.dumps(self.payload).encode("utf-8")


class PageFlowSalesIntakeTest(unittest.TestCase):
    def setUp(self):
        self.fingerprint = intake.client_fingerprint(TEST_SECRET, "192.0.2.10", "Synthetic Browser/1.0")
        self.challenge = intake.create_challenge(
            TEST_SECRET,
            self.fingerprint,
            issued_at=1_000,
            nonce="synthetic-challenge-nonce-20260808",
        )

    def normalized(self):
        return intake.normalize_browser_application(safe_browser_payload())

    def customer_payload(self):
        challenge = intake.verify_challenge(
            self.challenge,
            TEST_SECRET,
            self.fingerprint,
            now=1_005,
        )
        return intake.build_customer_core_payload(
            self.normalized(),
            source_application_id=intake.source_application_id_from_challenge(challenge),
            consented_at="2026-08-08T23:30:00+09:00",
        )

    def test_challenge_is_bound_to_client_and_time(self):
        result = intake.verify_challenge(self.challenge, TEST_SECRET, self.fingerprint, now=1_005)
        self.assertEqual(result["nonce"], "synthetic-challenge-nonce-20260808")
        with self.assertRaises(intake.PublicApplicationError):
            intake.verify_challenge(self.challenge, TEST_SECRET, "0" * 64, now=1_005)
        with self.assertRaises(intake.PublicApplicationError):
            intake.verify_challenge(self.challenge, TEST_SECRET, self.fingerprint, now=1_001)
        with self.assertRaises(intake.PublicApplicationError):
            intake.verify_challenge(self.challenge, TEST_SECRET, self.fingerprint, now=3_000)

    def test_short_secret_and_tampered_challenge_fail_closed(self):
        with self.assertRaises(intake.PublicApplicationError):
            intake.client_fingerprint("short", "192.0.2.1", "browser")
        encoded, signature = self.challenge.split(".", 1)
        changed = encoded[:-1] + ("A" if encoded[-1] != "A" else "B") + "." + signature
        with self.assertRaises(intake.PublicApplicationError):
            intake.verify_challenge(changed, TEST_SECRET, self.fingerprint, now=1_005)

    def test_browser_application_normalizes_minimum_data(self):
        normalized = self.normalized()
        self.assertEqual(normalized["contact_email"], "pageflow-safe@example.jp")
        self.assertEqual(normalized["project_scope"], "company_and_recruitment")
        self.assertNotIn("challenge_token", normalized)

    def test_honeypot_missing_consent_and_sensitive_summary_are_rejected(self):
        honeypot = safe_browser_payload()
        honeypot["website"] = "https://spam.example"
        with self.assertRaises(intake.PublicApplicationError):
            intake.normalize_browser_application(honeypot)

        consent = safe_browser_payload()
        consent["agree_privacy"] = False
        with self.assertRaises(intake.PublicApplicationError):
            intake.normalize_browser_application(consent)

        sensitive = safe_browser_payload()
        sensitive["request_summary"] = "診断名とパスワード、test-person@example.jpを掲載したい。"
        with self.assertRaises(intake.PublicApplicationError):
            intake.normalize_browser_application(sensitive)

    def test_invalid_dates_are_rejected(self):
        invalid = safe_browser_payload()
        invalid["desired_launch_on"] = "2026-99-99"
        with self.assertRaises(intake.PublicApplicationError):
            intake.normalize_browser_application(invalid)

    def test_customer_core_payload_has_matching_consent_evidence(self):
        payload = self.customer_payload()
        self.assertRegex(payload["source_application_id"], r"^pfai_[0-9a-f]{32}$")
        self.assertEqual(payload["schema_version"], "corevista.pageflow_public_intake.v1")
        self.assertEqual(payload["consent_evidence_hash"], intake.consent_evidence_hash(payload))
        self.assertTrue(all(payload[key] is True for key in intake.REQUIRED_CONFIRMATIONS))

    def test_stable_content_hash_keeps_real_consent_timestamp_separate(self):
        normalized = self.normalized()
        content_hash = intake.browser_application_content_hash(normalized)
        first = intake.build_customer_core_payload(
            normalized,
            source_application_id="pfai_0123456789abcdef0123456789abcdef",
            consented_at="2026-08-08T23:59:59+09:00",
        )
        replay = intake.build_customer_core_payload(
            normalized,
            source_application_id="pfai_0123456789abcdef0123456789abcdef",
            consented_at="2026-08-09T00:00:01+09:00",
        )
        self.assertNotEqual(first["consent_evidence_hash"], replay["consent_evidence_hash"])
        self.assertEqual(content_hash, intake.browser_application_content_hash(normalized))
        changed = dict(normalized)
        changed["request_summary"] = "同じ申込番号で変更された制作相談内容を競合として検出する。"
        self.assertNotEqual(content_hash, intake.browser_application_content_hash(changed))

    def test_delivery_signature_matches_customer_core_contract(self):
        payload = self.customer_payload()
        body, headers = intake.sign_customer_core_request(payload, DELIVERY_SECRET, timestamp=123456)
        expected = hmac.new(DELIVERY_SECRET.encode(), b"123456." + body, hashlib.sha256).hexdigest()
        self.assertEqual(headers["X-CoreVista-Signature"], f"v1={expected}")
        self.assertEqual(headers["Idempotency-Key"], payload["source_application_id"])

    def test_fake_customer_core_receipt_is_accepted_without_pii_echo(self):
        payload = self.customer_payload()
        received = {}

        def opener(request, timeout):
            received["timeout"] = timeout
            received["headers"] = dict(request.header_items())
            received["body"] = request.data
            return FakeResponse({
                "ok": True,
                "public_intake": {
                    "case_id": "PFAI-0123456789abcdefabcd",
                    "receipt_code": "PFAI-0123456789abcdefabcd",
                    "status": "received_for_review",
                    "retention_until": "2026-11-06",
                    "idempotent_replay": False,
                    "customer_created": False,
                    "contract_started": False,
                    "payment_started": False,
                    "credential_issued": False,
                    "email_sent": False,
                    "publication_started": False,
                },
            })

        receipt = intake.deliver_to_customer_core(
            "http://127.0.0.1:8770/api/integrations/pageflowai/public-intake",
            DELIVERY_SECRET,
            payload,
            opener=opener,
            allow_local_http=True,
        )
        self.assertEqual(receipt["receipt_code"], "PFAI-0123456789abcdefabcd")
        self.assertNotIn(payload["contact_email"], json.dumps(receipt))
        self.assertEqual(json.loads(received["body"]), payload)

    def test_side_effect_receipt_and_unsafe_target_are_rejected(self):
        payload = self.customer_payload()

        def unsafe_receipt(_request, _timeout):
            return FakeResponse({
                "ok": True,
                "public_intake": {
                    "case_id": "PFAI-0123456789abcdefabcd",
                    "receipt_code": "PFAI-0123456789abcdefabcd",
                    "status": "received_for_review",
                    "customer_created": True,
                    "contract_started": False,
                    "payment_started": False,
                    "credential_issued": False,
                    "email_sent": False,
                    "publication_started": False,
                },
            })

        with self.assertRaises(intake.DeliveryError):
            intake.deliver_to_customer_core(
                "http://127.0.0.1:8770/api/integrations/pageflowai/public-intake",
                DELIVERY_SECRET,
                payload,
                opener=unsafe_receipt,
                allow_local_http=True,
            )
        with self.assertRaises(intake.PublicApplicationError):
            intake.validate_delivery_url("http://customer-core.example/api/integrations/pageflowai/public-intake")
        with self.assertRaises(intake.PublicApplicationError):
            intake.validate_delivery_url("https://customer-core.example/api/wrong")
        with self.assertRaises(intake.PublicApplicationError):
            intake.validate_delivery_url(
                "https://customer-core.example/api/integrations/pageflowai/public-intake",
                allowed_hosts={"approved-customer-core.example"},
            )

    def test_outbox_schema_retry_and_html_safety(self):
        statements = "\n".join(intake.outbox_schema_statements())
        self.assertIn("pageflow_sales_intake_outbox", statements)
        self.assertIn("pageflow_sales_intake_rate_limits", statements)
        self.assertIn("purge_after", statements)
        self.assertIn("payload_deleted_at", statements)
        self.assertEqual(intake.retry_delay_seconds(1), 30)
        self.assertEqual(intake.retry_delay_seconds(99), 3600)
        page = intake.public_apply_html(self.challenge)
        self.assertIn("PageFlowAI 導入相談", page)
        self.assertIn("この送信だけでは契約・課金・公開が始まらない", page)
        self.assertNotIn(DELIVERY_SECRET, page)
        with self.assertRaises(intake.PublicApplicationError):
            intake.public_apply_html(self.challenge, terms_url="javascript:alert(1)")


if __name__ == "__main__":
    unittest.main()
