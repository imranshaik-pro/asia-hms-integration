"""Deterministic two-session MariaDB check on the disposable source site."""
from concurrent.futures import ThreadPoolExecutor
import os

import frappe


def run(site, site_connection):
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    if (not run_id.isascii() or not run_id.isdecimal()
            or site != f"phase2b-{run_id}.test"
            or os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
            or os.environ.get("GITHUB_REPOSITORY") != "imranshaik-pro/asia-hms-integration"
            or os.environ.get("GITHUB_REF") != "refs/heads/test/native-stage-a"
            or os.environ.get("GITHUB_RUN_ATTEMPT") != "1"):
        raise RuntimeError("Snapshot control requires the isolated first-attempt source site.")

    def writer():
        with site_connection(site):
            frappe.db.sql("UPDATE `ASIA_Stage132_Snapshot_Control` SET generation=2 WHERE id=1")
            frappe.db.commit()

    with site_connection(site):
        frappe.db.sql_ddl(
            "CREATE TABLE `ASIA_Stage132_Snapshot_Control` "
            "(id INT PRIMARY KEY, generation INT NOT NULL) ENGINE=InnoDB"
        )
        try:
            frappe.db.sql("INSERT INTO `ASIA_Stage132_Snapshot_Control` VALUES (1, 1)")
            frappe.db.commit()
            settings = frappe.db.sql(
                "SELECT @@SESSION.transaction_isolation, @@SESSION.innodb_snapshot_isolation"
            )[0]
            assert tuple(settings) == ("REPEATABLE-READ", 1)
            current = "SELECT generation FROM `ASIA_Stage132_Snapshot_Control` WHERE id=1"
            assert frappe.db.sql(current)[0][0] == 1
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(writer).result(timeout=15)
            assert frappe.db.sql(current)[0][0] == 1
            try:
                frappe.db.sql(current + " FOR UPDATE")
            except frappe.QueryDeadlockError as error:
                assert error.__cause__ is not None and error.__cause__.args[:1] == (1020,)
            else:
                raise AssertionError("Expected MariaDB 1020 from a stale native locking read.")
            frappe.db.rollback()
            assert frappe.db.sql(current + " FOR UPDATE")[0][0] == 2
            print("PASS disposable MariaDB snapshot control: 1020 and fresh read after full rollback.", flush=True)
        finally:
            frappe.db.rollback()
            frappe.db.sql_ddl("DROP TABLE `ASIA_Stage132_Snapshot_Control`")
