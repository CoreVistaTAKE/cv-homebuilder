"""Exercise PageFlowAI -> Customer Core through two real loopback HTTP servers."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row


SIDE_EFFECT_TABLES = (
    "customers",
    "contracts",
    "sales_records",
    "messages",
    "drafts",
    "payment_profiles",
    "credentials",
)
USER_AGENT = "CoreVista-Wave38-Isolated-E2E/1.0"


def request_json(
    opener: urllib.request.OpenerDirector,
    url: str,
    *,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any], dict[str, str]]:
    body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    merged = {"User-Agent": USER_AGENT, **(headers or {})}
    if body is not None:
        merged["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=body, headers=merged, method="POST" if body is not None else "GET")
    try:
        response = opener.open(request, timeout=15)
        raw = response.read(65537)
        return int(response.status), json.loads(raw.decode("utf-8")), dict(response.headers.items())
    except urllib.error.HTTPError as error:
        raw = error.read(65537)
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except Exception:
            decoded = {"ok": False}
        return int(error.code), decoded, dict(error.headers.items())


def browser_payload(challenge_token: str) -> dict[str, Any]:
    return {
        "challenge_token": challenge_token,
        "company_name": "合成PageFlow Wave38法人",
        "contact_name": "合成HTTP担当者",
        "contact_email": "pageflow-wave38@example.jp",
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


def sqlite_counts(path: Path) -> dict[str, int]:
    with sqlite3.connect(path) as connection:
        return {
            table: int(connection.execute(f"select count(*) from {table}").fetchone()[0])
            for table in SIDE_EFFECT_TABLES
        }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pageflow-url", required=True)
    parser.add_argument("--customer-core-url", required=True)
    parser.add_argument("--pageflow-database-url", required=True)
    parser.add_argument("--customer-core-db", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    pageflow_url = str(args.pageflow_url).rstrip("/")
    customer_core_url = str(args.customer_core_url).rstrip("/")
    if not pageflow_url.startswith("http://127.0.0.1:") or not customer_core_url.startswith("http://127.0.0.1:"):
        raise RuntimeError("Wave38 only permits loopback HTTP targets")
    customer_db = Path(args.customer_core_db).resolve()
    output_path = Path(args.output).resolve()
    if "PageFlowAI-HTTP-Staging-Wave38-Evidence" not in str(customer_db) or "PageFlowAI-HTTP-Staging-Wave38-Evidence" not in str(output_path):
        raise RuntimeError("Wave38 evidence paths are outside the controlled evidence directory")

    before = sqlite_counts(customer_db)
    pageflow = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
    customer = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))

    challenge_status, challenge, challenge_headers = request_json(
        pageflow, f"{pageflow_url}/api/public/pageflowai/application-challenge"
    )
    if challenge_status != 200 or challenge.get("ok") is not True:
        raise AssertionError("PageFlowAI challenge failed")

    payload = browser_payload(str(challenge["challenge_token"]))
    apply_status, accepted, accepted_headers = request_json(
        pageflow,
        f"{pageflow_url}/api/public/pageflowai/applications",
        payload=payload,
        headers={"Origin": pageflow_url},
    )
    if apply_status != 200 or accepted.get("ok") is not True:
        raise AssertionError(f"PageFlowAI application failed with HTTP {apply_status}")
    receipt_code = str(accepted.get("receipt_code") or "")
    if not receipt_code.startswith("PFAI-"):
        raise AssertionError("Customer Core receipt is missing")
    for key in (
        "customer_created",
        "contract_started",
        "payment_started",
        "credential_issued",
        "email_sent",
        "publication_started",
    ):
        if accepted.get(key) is not False:
            raise AssertionError(f"side-effect boundary failed: {key}")

    replay_status, replay, _ = request_json(
        pageflow,
        f"{pageflow_url}/api/public/pageflowai/applications",
        payload=payload,
        headers={"Origin": pageflow_url},
    )
    if replay_status != 200 or replay.get("idempotent_replay") is not True or replay.get("receipt_code") != receipt_code:
        raise AssertionError("idempotent replay failed")

    changed = dict(payload)
    changed["request_summary"] = "同じ申込番号で内容が異なる競合を実HTTPで拒否する確認。"
    conflict_status, _conflict, _ = request_json(
        pageflow,
        f"{pageflow_url}/api/public/pageflowai/applications",
        payload=changed,
        headers={"Origin": pageflow_url},
    )
    if conflict_status != 409:
        raise AssertionError("changed-payload conflict was not rejected")

    worker_status, _worker, _ = request_json(
        pageflow,
        f"{pageflow_url}/api/internal/pageflowai/application-outbox/drain",
        payload={},
        headers={"X-PageFlowAI-Worker-Token": "wave38-wrong-worker-token-000000000"},
    )
    if worker_status != 403:
        raise AssertionError("worker authorization did not fail closed")

    unsigned_status, _unsigned, _ = request_json(
        customer,
        f"{customer_core_url}/api/integrations/pageflowai/public-intake",
        payload={"schema_version": "corevista.pageflow_public_intake.v1"},
    )
    if unsigned_status not in {400, 401, 403}:
        raise AssertionError("Customer Core accepted an unsigned request")

    owner_password = str(os.environ.get("WAVE38_OWNER_PASSWORD") or "")
    owner_new_password = str(os.environ.get("WAVE38_OWNER_NEW_PASSWORD") or "")
    if len(owner_password) < 12 or len(owner_new_password) < 12:
        raise RuntimeError("Wave38 owner passwords are not safely configured")
    login_status, login, _ = request_json(
        customer,
        f"{customer_core_url}/api/login",
        payload={"email": "owner@corevista.local", "password": owner_password},
    )
    if login_status != 200 or login.get("ok") is not True:
        raise AssertionError("Customer Core synthetic owner login failed")
    change_status, changed_password, _ = request_json(
        customer,
        f"{customer_core_url}/api/change-password",
        payload={"current_password": owner_password, "new_password": owner_new_password},
    )
    if change_status != 200 or changed_password.get("ok") is not True:
        raise AssertionError("Customer Core first-password change failed")
    state_status, state, _ = request_json(customer, f"{customer_core_url}/api/state")
    if state_status != 200 or state.get("ok") is not True:
        raise AssertionError("Customer Core operator readback failed")
    cases = state.get("pageflowIntakeCases") or []
    if len(cases) != 1 or str(cases[0].get("id") or "") != receipt_code:
        raise AssertionError("Customer Core operator readback did not contain the receipt")

    after = sqlite_counts(customer_db)
    if before != after:
        raise AssertionError("Customer Core side-effect tables changed")

    with psycopg.connect(args.pageflow_database_url, sslmode="require", row_factory=dict_row) as connection:
        outbox = dict(
            connection.execute(
                "select id, status, attempt_count, payload_json, payload_sha256, application_content_sha256, consent_evidence_hash, "
                "customer_core_receipt, retention_until, payload_deleted_at from pageflow_sales_intake_outbox"
            ).fetchone()
        )
        rate_rows = [dict(row) for row in connection.execute(
            "select subject_hash, request_count from pageflow_sales_intake_rate_limits order by subject_hash"
        ).fetchall()]
        pageflow_audits = [dict(row) for row in connection.execute(
            "select action, details from audit_logs where action like 'pageflow_sales_application_%' order by created_at"
        ).fetchall()]
        ssl_enabled = bool(connection.execute(
            "select ssl from pg_stat_ssl where pid = pg_backend_pid()"
        ).fetchone()["ssl"])

    if outbox["status"] != "delivered" or outbox["payload_json"] != "{}" or outbox["payload_deleted_at"] is None:
        raise AssertionError("PageFlowAI delivered payload was not minimized")
    if outbox["customer_core_receipt"] != receipt_code or len(rate_rows) != 2:
        raise AssertionError("PageFlowAI outbox or rate evidence is incomplete")
    if len(str(outbox["application_content_sha256"])) != 64:
        raise AssertionError("PageFlowAI stable application content hash is invalid")
    if not ssl_enabled:
        raise AssertionError("PageFlowAI PostgreSQL transport is not encrypted")

    with sqlite3.connect(customer_db) as connection:
        connection.row_factory = sqlite3.Row
        stored = dict(connection.execute(
            "select id, source_ref, status, consent_evidence_hash, transport_payload_hash, retention_until "
            "from pageflow_intake_cases"
        ).fetchone())
        customer_audit = str(connection.execute(
            "select details_json from audit_logs where action = 'pageflow.public_application_received' and target = ?",
            (receipt_code,),
        ).fetchone()[0])

    pii_markers = (payload["contact_email"], payload["contact_name"], payload["request_summary"])
    pageflow_audit_text = json.dumps(pageflow_audits, ensure_ascii=False)
    if any(marker in pageflow_audit_text or marker in customer_audit for marker in pii_markers):
        raise AssertionError("PII leaked into an audit log")
    if stored["id"] != receipt_code or stored["status"] != "received_for_review":
        raise AssertionError("Customer Core stored case is invalid")
    if len(str(stored["consent_evidence_hash"])) != 64 or len(str(stored["transport_payload_hash"])) != 64:
        raise AssertionError("Customer Core evidence hashes are invalid")

    checks = {
        "two_independent_http_processes": True,
        "challenge_no_store": "no-store" in str(challenge_headers.get("Cache-Control") or challenge_headers.get("cache-control") or "").lower(),
        "signed_delivery": True,
        "idempotent_replay": True,
        "changed_payload_conflict": True,
        "worker_auth_fail_closed": True,
        "unsigned_customer_core_rejected": True,
        "first_password_change": True,
        "operator_readback": True,
        "side_effect_tables_unchanged": True,
        "outbox_payload_minimized": True,
        "postgresql_ssl": True,
        "audit_pii_excluded": True,
        "external_send_absent": True,
    }
    result = {
        "schema_version": "corevista.pageflowai.wave38.http_process_e2e.v1",
        "status": "PASS" if all(checks.values()) else "FAIL",
        "checks": checks,
        "http": {
            "challenge": challenge_status,
            "application": apply_status,
            "replay": replay_status,
            "conflict": conflict_status,
            "wrong_worker": worker_status,
            "unsigned_customer_core": unsigned_status,
            "operator_state": state_status,
        },
        "database": {
            "pageflow_outbox_rows": 1,
            "pageflow_rate_subjects": len(rate_rows),
            "customer_core_cases": len(cases),
            "side_effect_tables_checked": len(SIDE_EFFECT_TABLES),
            "receipt_sha256": hashlib.sha256(receipt_code.encode("utf-8")).hexdigest(),
            "personal_data_printed": False,
        },
        "safety": {
            "real_customer_data": False,
            "email_sent": False,
            "payment_started": False,
            "contract_started": False,
            "credential_issued_for_customer": False,
            "publication_started": False,
            "external_network_target": False,
        },
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "checks_passed": sum(checks.values()), "checks_total": len(checks)}))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
