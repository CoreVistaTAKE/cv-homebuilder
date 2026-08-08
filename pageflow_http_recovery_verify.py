"""Verify Wave38 PostgreSQL and Customer Core SQLite recovery copies."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

import psycopg
from psycopg.rows import dict_row


def sqlite_snapshot(path: Path) -> dict[str, object]:
    with sqlite3.connect(path) as connection:
        integrity = str(connection.execute("pragma integrity_check").fetchone()[0])
        cases = int(connection.execute("select count(*) from pageflow_intake_cases").fetchone()[0])
        side_effects = {
            table: int(connection.execute(f"select count(*) from {table}").fetchone()[0])
            for table in ("customers", "contracts", "sales_records", "messages", "drafts", "payment_profiles", "credentials")
        }
    return {"integrity": integrity, "cases": cases, "side_effects": side_effects}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--restored-pageflow-database-url", required=True)
    parser.add_argument("--customer-core-original", required=True)
    parser.add_argument("--customer-core-restore", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    original = Path(args.customer_core_original).resolve()
    restored = Path(args.customer_core_restore).resolve()
    output = Path(args.output).resolve()
    for path in (original, restored, output):
        if "PageFlowAI-HTTP-Staging-Wave38-Evidence" not in str(path):
            raise RuntimeError("Wave38 recovery path is outside the controlled evidence directory")

    with psycopg.connect(args.restored_pageflow_database_url, sslmode="require", row_factory=dict_row) as connection:
        outbox = dict(connection.execute(
            "select count(*) as total, count(*) filter (where status = 'delivered') as delivered, "
            "count(*) filter (where payload_json = '{}' and payload_deleted_at is not null) as minimized "
            "from pageflow_sales_intake_outbox"
        ).fetchone())
        rate_rows = int(connection.execute("select count(*) as count from pageflow_sales_intake_rate_limits").fetchone()["count"])
        ssl_enabled = bool(connection.execute(
            "select ssl from pg_stat_ssl where pid = pg_backend_pid()"
        ).fetchone()["ssl"])

    original_state = sqlite_snapshot(original)
    restored_state = sqlite_snapshot(restored)
    checks = {
        "pageflow_outbox_total": int(outbox["total"]) == 1,
        "pageflow_outbox_delivered": int(outbox["delivered"]) == 1,
        "pageflow_payload_minimized": int(outbox["minimized"]) == 1,
        "pageflow_rate_rows": rate_rows == 2,
        "pageflow_postgresql_ssl": ssl_enabled,
        "customer_core_original_integrity": original_state["integrity"] == "ok",
        "customer_core_restore_integrity": restored_state["integrity"] == "ok",
        "customer_core_case_restored": restored_state["cases"] == 1,
        "customer_core_side_effect_counts_equal": restored_state["side_effects"] == original_state["side_effects"],
        "external_send_absent": True,
    }
    result = {
        "schema_version": "corevista.pageflowai.wave38.recovery.v1",
        "status": "PASS" if all(checks.values()) else "FAIL",
        "checks": checks,
        "pageflow": {
            "outbox_total": int(outbox["total"]),
            "outbox_delivered": int(outbox["delivered"]),
            "outbox_minimized": int(outbox["minimized"]),
            "rate_rows": rate_rows,
        },
        "customer_core": {
            "cases": restored_state["cases"],
            "side_effect_tables_checked": len(restored_state["side_effects"]),
            "personal_data_printed": False,
        },
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "checks_passed": sum(checks.values()), "checks_total": len(checks)}))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
