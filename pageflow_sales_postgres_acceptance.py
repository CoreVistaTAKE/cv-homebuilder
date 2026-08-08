"""Synthetic local-PostgreSQL acceptance for the PageFlowAI sales outbox."""

from __future__ import annotations

import argparse
import json
import uuid
from urllib.parse import urlparse

import psycopg
from psycopg.rows import dict_row

import pageflow_sales_intake as intake


def require_local_postgres(url: str) -> str:
    parsed = urlparse(str(url or ""))
    if parsed.scheme not in {"postgresql", "postgres"} or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise RuntimeError("acceptance refuses non-local PostgreSQL")
    return url


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", required=True)
    args = parser.parse_args()
    database_url = require_local_postgres(args.database_url)

    synthetic = intake.normalize_browser_application({
        "company_name": "合成PageFlow PostgreSQL確認法人",
        "contact_name": "合成DB担当者",
        "contact_email": "pageflow-postgres@example.jp",
        "project_scope": "company_and_recruitment",
        "request_summary": "企業サイトと採用ページの制作範囲、公開手順、運用方法について相談したい。",
        "desired_launch_on": "2026-10-01",
        "website": "",
        **{key: True for key in intake.REQUIRED_CONFIRMATIONS},
    })
    source_id = f"pfai_{uuid.uuid4().hex}"
    payload = intake.build_customer_core_payload(
        synthetic,
        source_application_id=source_id,
        consented_at="2026-08-08T23:50:00+09:00",
    )
    payload_json = intake.canonical_json_bytes(payload).decode("utf-8")
    payload_hash = intake.sha256_hex(payload_json)
    application_content_hash = intake.browser_application_content_hash(synthetic)
    rate_hash = intake.rate_subject_hash(
        "pageflow-postgres-rate-test-secret-20260808",
        "email",
        synthetic["contact_email"],
    )
    window = 1_786_191_300

    with psycopg.connect(database_url, autocommit=True, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            for statement in intake.outbox_schema_statements():
                cur.execute(statement)
            cur.execute(
                """
                INSERT INTO pageflow_sales_intake_outbox
                  (id, payload_json, payload_sha256, application_content_sha256, consent_evidence_hash, status, next_attempt_at)
                VALUES (%s, %s, %s, %s, %s, 'queued', NOW())
                RETURNING id, status, attempt_count
                """,
                (source_id, payload_json, payload_hash, application_content_hash, payload["consent_evidence_hash"]),
            )
            queued = dict(cur.fetchone())
            cur.execute(
                """
                INSERT INTO pageflow_sales_intake_outbox
                  (id, payload_json, payload_sha256, application_content_sha256, consent_evidence_hash, status, next_attempt_at)
                VALUES (%s, %s, %s, %s, %s, 'queued', NOW())
                ON CONFLICT(id) DO NOTHING
                RETURNING id
                """,
                (source_id, payload_json, payload_hash, application_content_hash, payload["consent_evidence_hash"]),
            )
            idempotent_duplicate_inserted = cur.fetchone() is not None
            counts = []
            for _ in range(4):
                cur.execute(
                    """
                    INSERT INTO pageflow_sales_intake_rate_limits
                      (subject_hash, window_started_at, request_count, updated_at)
                    VALUES (%s, %s, 1, NOW())
                    ON CONFLICT(subject_hash, window_started_at)
                    DO UPDATE SET request_count = pageflow_sales_intake_rate_limits.request_count + 1,
                                  updated_at = NOW()
                    RETURNING request_count
                    """,
                    (rate_hash, window),
                )
                counts.append(int(cur.fetchone()["request_count"]))
            cur.execute(
                """
                UPDATE pageflow_sales_intake_outbox
                SET status = 'delivered', attempt_count = attempt_count + 1,
                    next_attempt_at = NULL, customer_core_receipt = %s,
                    retention_until = %s, payload_json = '{}', payload_deleted_at = NOW(),
                    updated_at = NOW()
                WHERE id = %s
                RETURNING id, status, attempt_count, customer_core_receipt, retention_until,
                          payload_sha256, application_content_sha256, consent_evidence_hash,
                          payload_json, payload_deleted_at
                """,
                ("PFAI-0123456789abcdefabcd", "2026-11-06", source_id),
            )
            delivered = dict(cur.fetchone())
            cur.execute(
                """
                SELECT column_name, is_nullable
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'pageflow_sales_intake_outbox'
                ORDER BY ordinal_position
                """
            )
            columns = [dict(row) for row in cur.fetchall()]
            cur.execute("SELECT COUNT(*) AS count FROM pageflow_sales_intake_outbox")
            outbox_rows = int(cur.fetchone()["count"])

    required_columns = {
        "id",
        "payload_json",
        "payload_sha256",
        "application_content_sha256",
        "consent_evidence_hash",
        "status",
        "attempt_count",
        "next_attempt_at",
        "last_error_code",
        "customer_core_receipt",
        "retention_until",
        "purge_after",
        "payload_deleted_at",
        "created_at",
        "updated_at",
    }
    actual_columns = {row["column_name"] for row in columns}
    checks = {
        "migration": required_columns.issubset(actual_columns),
        "queued": queued["status"] == "queued" and int(queued["attempt_count"]) == 0,
        "idempotent_insert": idempotent_duplicate_inserted is False and outbox_rows == 1,
        "rate_limit_atomic": counts == [1, 2, 3, 4],
        "delivered": delivered["status"] == "delivered" and int(delivered["attempt_count"]) == 1,
        "payload_hash": delivered["payload_sha256"] == payload_hash,
        "application_content_hash": delivered["application_content_sha256"] == application_content_hash,
        "consent_hash": delivered["consent_evidence_hash"] == payload["consent_evidence_hash"],
        "receipt": delivered["customer_core_receipt"] == "PFAI-0123456789abcdefabcd",
        "delivered_payload_minimized": delivered["payload_json"] == "{}" and delivered["payload_deleted_at"] is not None,
    }
    status = "PASS" if all(checks.values()) else "FAIL"
    print(json.dumps({
        "status": status,
        "checks": checks,
        "outbox_rows": outbox_rows,
        "rate_counts": counts,
        "source_application_id": source_id,
        "personal_data_printed": False,
        "external_send": False,
    }, ensure_ascii=False, sort_keys=True))
    return 0 if status == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
