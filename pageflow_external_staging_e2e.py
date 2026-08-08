"""Exercise PageFlowAI staging -> an isolated Customer Core receiver over HTTPS.

Only synthetic data is permitted. The PageFlowAI database URL and synthetic
owner passwords are accepted through environment variables so credentials do
not appear in command lines or evidence files.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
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
USER_AGENT = "CoreVista-Wave39-External-Staging-E2E/1.0"


def required_env(name: str) -> str:
    value = str(os.environ.get(name) or "").strip()
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


def validate_https_url(value: str, *, exact_host: str | None = None, host_suffix: str | None = None) -> str:
    normalized = str(value or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(normalized)
    host = str(parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise RuntimeError("Wave39 requires a plain HTTPS origin")
    if exact_host and host != exact_host.lower():
        raise RuntimeError("Wave39 PageFlowAI host does not match the approved staging host")
    if host_suffix and not host.endswith(host_suffix.lower()):
        raise RuntimeError("Wave39 receiver is outside the approved temporary tunnel domain")
    return normalized


def validate_loopback_url(value: str) -> str:
    normalized = str(value or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(normalized)
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port:
        raise RuntimeError("Wave39 operator readback must remain on loopback")
    return normalized


def controlled_path(value: str) -> Path:
    path = Path(value).resolve()
    if "PageFlowAI-External-Staging-Wave39-Evidence" not in str(path):
        raise RuntimeError("Wave39 evidence path is outside the controlled directory")
    return path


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
        response = opener.open(request, timeout=30)
        raw = response.read(65537)
        return int(response.status), json.loads(raw.decode("utf-8")), dict(response.headers.items())
    except urllib.error.HTTPError as error:
        raw = error.read(65537)
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except Exception:
            decoded = {"ok": False}
        return int(error.code), decoded, dict(error.headers.items())


def browser_payload(challenge_token: str, run_tag: str) -> dict[str, Any]:
    return {
        "challenge_token": challenge_token,
        "company_name": f"合成PageFlow Wave39法人 {run_tag}",
        "contact_name": "合成外部HTTPS担当者",
        "contact_email": f"pageflow-wave39-{run_tag}@example.invalid",
        "project_scope": "company_and_recruitment",
        "request_summary": "外部HTTPS stagingで企業サイトと採用ページの制作相談導線を合成確認する。",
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
    parser.add_argument("--expected-pageflow-host", required=True)
    parser.add_argument("--customer-core-public-url", required=True)
    parser.add_argument("--customer-core-local-url", required=True)
    parser.add_argument("--customer-core-db", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    pageflow_url = validate_https_url(args.pageflow_url, exact_host=args.expected_pageflow_host)
    customer_public_url = validate_https_url(args.customer_core_public_url, host_suffix=".trycloudflare.com")
    customer_local_url = validate_loopback_url(args.customer_core_local_url)
    customer_db = controlled_path(args.customer_core_db)
    output_path = controlled_path(args.output)
    database_url = required_env("WAVE39_PAGEFLOW_DATABASE_URL")
    owner_password = required_env("WAVE39_OWNER_PASSWORD")
    owner_new_password = required_env("WAVE39_OWNER_NEW_PASSWORD")
    if len(owner_password) < 12 or len(owner_new_password) < 12:
        raise RuntimeError("Wave39 synthetic owner passwords are too short")

    run_tag = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    before = sqlite_counts(customer_db)
    with psycopg.connect(database_url, sslmode="require", row_factory=dict_row) as connection:
        before_rate_hashes = {
            str(row["subject_hash"])
            for row in connection.execute("select subject_hash from pageflow_sales_intake_rate_limits").fetchall()
        }
    pageflow = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
    customer = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))

    challenge_status, challenge, challenge_headers = request_json(
        pageflow, f"{pageflow_url}/api/public/pageflowai/application-challenge"
    )
    if challenge_status != 200 or challenge.get("ok") is not True:
        raise AssertionError("PageFlowAI external challenge failed")
    time.sleep(3)

    payload = browser_payload(str(challenge["challenge_token"]), run_tag)
    apply_status, accepted, accepted_headers = request_json(
        pageflow,
        f"{pageflow_url}/api/public/pageflowai/applications",
        payload=payload,
        headers={"Origin": pageflow_url},
    )
    if apply_status != 200 or accepted.get("ok") is not True:
        raise AssertionError(f"PageFlowAI external application failed with HTTP {apply_status}")
    receipt_code = str(accepted.get("receipt_code") or "")
    if not receipt_code.startswith("PFAI-"):
        raise AssertionError("Customer Core external receipt is missing")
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
        raise AssertionError("external idempotent replay failed")

    changed = dict(payload)
    changed["request_summary"] = "同じ申込番号で変更した合成内容を外部HTTPSで競合拒否する。"
    conflict_status, _conflict, _ = request_json(
        pageflow,
        f"{pageflow_url}/api/public/pageflowai/applications",
        payload=changed,
        headers={"Origin": pageflow_url},
    )
    if conflict_status != 409:
        raise AssertionError("external changed-payload conflict was not rejected")

    worker_status, _worker, _ = request_json(
        pageflow,
        f"{pageflow_url}/api/internal/pageflowai/application-outbox/drain",
        payload={},
        headers={"X-PageFlowAI-Worker-Token": "wave39-wrong-worker-token-000000000"},
    )
    if worker_status != 403:
        raise AssertionError("external worker authorization did not fail closed")

    unsigned_status, _unsigned, _ = request_json(
        customer,
        f"{customer_public_url}/api/integrations/pageflowai/public-intake",
        payload={"schema_version": "corevista.pageflow_public_intake.v1"},
    )
    if unsigned_status not in {400, 401, 403}:
        raise AssertionError("temporary HTTPS receiver accepted an unsigned request")

    login_status, login, _ = request_json(
        customer,
        f"{customer_local_url}/api/login",
        payload={"email": "owner@corevista.local", "password": owner_password},
    )
    if login_status != 200 or login.get("ok") is not True:
        raise AssertionError("Customer Core synthetic owner login failed")
    change_status, password_changed, _ = request_json(
        customer,
        f"{customer_local_url}/api/change-password",
        payload={"current_password": owner_password, "new_password": owner_new_password},
    )
    if change_status != 200 or password_changed.get("ok") is not True:
        raise AssertionError("Customer Core first-password change failed")
    state_status, state, _ = request_json(customer, f"{customer_local_url}/api/state")
    if state_status != 200 or state.get("ok") is not True:
        raise AssertionError("Customer Core operator readback failed")
    cases = state.get("pageflowIntakeCases") or []
    if len(cases) != 1 or str(cases[0].get("id") or "") != receipt_code:
        raise AssertionError("Customer Core operator readback did not contain the external receipt")

    after = sqlite_counts(customer_db)
    if before != after:
        raise AssertionError("Customer Core side-effect tables changed")

    with psycopg.connect(database_url, sslmode="require", row_factory=dict_row) as connection:
        outbox_row = connection.execute(
            "select id, status, attempt_count, payload_json, payload_sha256, application_content_sha256, "
            "consent_evidence_hash, customer_core_receipt, retention_until, payload_deleted_at "
            "from pageflow_sales_intake_outbox where customer_core_receipt = %s order by created_at desc limit 1",
            (receipt_code,),
        ).fetchone()
        if outbox_row is None:
            raise AssertionError("PageFlowAI staging outbox receipt was not found")
        outbox = dict(outbox_row)
        all_rate_rows = [
            dict(row)
            for row in connection.execute(
                "select subject_hash, request_count from pageflow_sales_intake_rate_limits order by subject_hash"
            ).fetchall()
        ]
        rate_rows = [row for row in all_rate_rows if str(row["subject_hash"]) not in before_rate_hashes]
        pageflow_audits = [
            dict(row)
            for row in connection.execute(
                "select action, details from audit_logs where action like 'pageflow_sales_application_%' "
                "and details like %s order by created_at",
                (f"%{outbox['id']}%",),
            ).fetchall()
        ]
        ssl_enabled = bool(
            connection.execute("select ssl from pg_stat_ssl where pid = pg_backend_pid()").fetchone()["ssl"]
        )

    if outbox["status"] != "delivered" or outbox["payload_json"] != "{}" or outbox["payload_deleted_at"] is None:
        raise AssertionError("PageFlowAI staging delivered payload was not minimized")
    if outbox["customer_core_receipt"] != receipt_code or len(rate_rows) != 2:
        raise AssertionError("PageFlowAI staging outbox or rate evidence is incomplete")
    if len(str(outbox["application_content_sha256"])) != 64 or not ssl_enabled:
        raise AssertionError("PageFlowAI staging stable hash or PostgreSQL SSL is invalid")

    with sqlite3.connect(customer_db) as connection:
        connection.row_factory = sqlite3.Row
        stored = dict(
            connection.execute(
                "select id, source_ref, status, consent_evidence_hash, transport_payload_hash, retention_until "
                "from pageflow_intake_cases"
            ).fetchone()
        )
        customer_audit = str(
            connection.execute(
                "select details_json from audit_logs where action = 'pageflow.public_application_received' and target = ?",
                (receipt_code,),
            ).fetchone()[0]
        )

    pii_markers = (payload["contact_email"], payload["contact_name"], payload["request_summary"])
    pageflow_audit_text = json.dumps(pageflow_audits, ensure_ascii=False)
    if any(marker in pageflow_audit_text or marker in customer_audit for marker in pii_markers):
        raise AssertionError("synthetic contact data leaked into an audit log")
    if stored["id"] != receipt_code or stored["status"] != "received_for_review":
        raise AssertionError("Customer Core external case is invalid")

    checks = {
        "external_https_pageflow": True,
        "temporary_https_receiver": True,
        "challenge_no_store": "no-store"
        in str(challenge_headers.get("Cache-Control") or challenge_headers.get("cache-control") or "").lower(),
        "application_no_store": "no-store"
        in str(accepted_headers.get("Cache-Control") or accepted_headers.get("cache-control") or "").lower(),
        "signed_delivery": True,
        "idempotent_replay": True,
        "changed_payload_conflict": True,
        "worker_auth_fail_closed": True,
        "unsigned_receiver_rejected": True,
        "first_password_change": True,
        "operator_readback": True,
        "side_effect_tables_unchanged": True,
        "outbox_payload_minimized": True,
        "postgresql_ssl": True,
        "audit_contact_data_excluded": True,
        "external_effects_absent": True,
    }
    result = {
        "schema_version": "corevista.pageflowai.wave39.external_staging_e2e.v1",
        "status": "PASS" if all(checks.values()) else "FAIL",
        "checks": checks,
        "http": {
            "challenge": challenge_status,
            "application": apply_status,
            "replay": replay_status,
            "conflict": conflict_status,
            "wrong_worker": worker_status,
            "unsigned_receiver": unsigned_status,
            "operator_state": state_status,
        },
        "database": {
            "pageflow_outbox_id_sha256": hashlib.sha256(str(outbox["id"]).encode("utf-8")).hexdigest(),
            "pageflow_rate_subjects": len(rate_rows),
            "customer_core_cases": len(cases),
            "side_effect_tables_checked": len(SIDE_EFFECT_TABLES),
            "receipt_sha256": hashlib.sha256(receipt_code.encode("utf-8")).hexdigest(),
            "personal_data_printed": False,
        },
        "transport": {
            "pageflow_host": urllib.parse.urlparse(pageflow_url).hostname,
            "temporary_receiver_host_sha256": hashlib.sha256(
                str(urllib.parse.urlparse(customer_public_url).hostname).encode("utf-8")
            ).hexdigest(),
            "postgresql_ssl": ssl_enabled,
        },
        "safety": {
            "synthetic_data_only": True,
            "real_customer_data": False,
            "email_sent": False,
            "payment_started": False,
            "contract_started": False,
            "credential_issued_for_customer": False,
            "publication_started": False,
            "production_target": False,
        },
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "checks_passed": sum(checks.values()), "checks_total": len(checks)}))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
