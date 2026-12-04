"""Read-only Stage A origin reconciliation checks on a restored synthetic site."""

import json
import os
import re
import sys
from pathlib import Path

import frappe


TABLES = (
    "Patient", "Patient Encounter", "ASIA Rx Handoff", "ASIA Rx Item",
    "ASIA Invoice Origin", "Sales Invoice", "Sales Invoice Item", "Comment",
    "GL Entry", "Stock Ledger Entry", "Payment Ledger Entry",
    "Stock Reservation Entry", "Serial and Batch Bundle", "Bin",
)
ORPHAN_REASON = "ASIA Stage A orphan or duplicate associations require reconciliation before migration."
MISMATCH_REASON = "An existing ASIA origin requires reconciliation before migration."


def validate_target(env, source, restored, port, read_config):
    run_id = env.get("GITHUB_RUN_ID", "")
    if (
        env.get("GITHUB_ACTIONS") != "true"
        or env.get("RUNNER_ENVIRONMENT") != "github-hosted"
        or env.get("GITHUB_REPOSITORY") != "imranshaik-pro/asia-hms-integration"
        or env.get("GITHUB_REF") != "refs/heads/test/native-stage-a"
        or not re.fullmatch(r"[0-9]+", run_id)
        or source != f"phase2b-{run_id}.test"
        or restored != f"phase2b-{run_id}-restore.test"
        or not 1 <= port <= 65535
    ):
        raise RuntimeError("PH-07 requires the job-owned synthetic restore.")
    configs = [read_config(site) for site in (source, restored)]
    if any(
        config.get("db_host") != "127.0.0.1"
        or str(config.get("db_port")) != str(port)
        or not config.get("db_name")
        for config in configs
    ) or configs[0]["db_name"] == configs[1]["db_name"]:
        raise RuntimeError("PH-07 requires distinct databases on the same job-local service.")
    return run_id


def read_config(site):
    return json.loads((Path(site) / "site_config.json").read_text(encoding="utf-8"))


def snapshot():
    return {table: frappe.get_all(table, fields=["*"], order_by="name") for table in TABLES}


def insert_fault_row(doctype, name, **fields):
    # Synthetic corruption fixtures are isolated by the restored-site gate and
    # a savepoint. They contain no stock or financial ledger rows.
    doc = frappe.get_doc({"doctype": doctype, "name": name, **fields})
    doc.db_insert()
    assert frappe.db.exists(doctype, name)


def check_fault(label, create_fixture, reason, audit):
    savepoint = f"asia_ph07_{label}"
    before = snapshot()
    frappe.db.savepoint(savepoint)
    try:
        create_fixture()
        with_fault = snapshot()
        assert with_fault != before
        try:
            audit()
        except frappe.ValidationError as exc:
            if str(exc) != reason:
                raise AssertionError(f"PH-07 {label} returned a different validation reason.") from None
        else:
            raise AssertionError(f"PH-07 {label} failed to report a discrepancy.")
        assert snapshot() == with_fault, f"PH-07 {label} reconciliation modified records."
    finally:
        frappe.db.rollback(save_point=savepoint)
    assert snapshot() == before, f"PH-07 {label} fixture rollback changed the restored baseline."


def run(source, restored, port):
    run_id = validate_target(os.environ, source, restored, port, read_config)
    frappe.init(site=restored)
    try:
        frappe.connect()
        frappe.set_user("Administrator")
        from asia_hms_integration.invoice_draft import STAGE_A_WARNING
        from asia_hms_integration.phase3a_origin_backfill import legacy_origin_summary

        assert frappe.db.count("Patient", {"first_name": f"ASIA CI Synthetic {run_id}"}) == 1
        assert legacy_origin_summary() == {"linked_drafts": 0, "registered_origins": 0, "pending_origins": 0}

        def orphan():
            insert_fault_row("Sales Invoice", "ASIA-CI-RESTORE-ORPHAN", remarks=STAGE_A_WARNING)

        def mismatch():
            handoff = "ASIA-CI-RESTORE-HANDOFF"
            expected = "ASIA-CI-RESTORE-EXPECTED"
            unrelated = "ASIA-CI-RESTORE-UNRELATED"
            insert_fault_row("Sales Invoice", expected)
            insert_fault_row("Sales Invoice", unrelated)
            insert_fault_row("ASIA Rx Handoff", handoff, draft_sales_invoice=expected)
            insert_fault_row("ASIA Invoice Origin", handoff, handoff=handoff, sales_invoice=unrelated)

        check_fault("orphan", orphan, ORPHAN_REASON, legacy_origin_summary)
        check_fault("mismatch", mismatch, MISMATCH_REASON, legacy_origin_summary)
        print("Stage A native case PH-07: " + json.dumps({
            "isolatedRestoreVerified": True,
            "orphanReported": True,
            "mismatchReported": True,
            "repairPerformed": False,
        }, sort_keys=True), flush=True)
    finally:
        frappe.destroy()


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit("Expected source site, restored site and disposable database port.")
    run(sys.argv[1], sys.argv[2], int(sys.argv[3]))
