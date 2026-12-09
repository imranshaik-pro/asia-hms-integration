"""Stage A functional acceptance on a job-owned synthetic Frappe site."""

import json
import os
import re
import secrets
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from functools import partial
from pathlib import Path
from runpy import run_path
from threading import Barrier, local
from traceback import walk_tb

from native_stage_a_diagnostics import RequiredResponseError
from unittest.mock import patch

import frappe
import frappe.app
import frappe.handler
from erpnext.setup.setup_wizard.setup_wizard import setup_complete
from frappe.app import application
from frappe.model.base_document import get_controller
from frappe.permissions import add_permission, update_permission_property
from frappe.utils import add_days, nowdate
from werkzeug.test import Client

import native_stage_a_stock as native_stock
from asia_hms_integration import invoice_draft


HANDOFF = "ASIA Rx Handoff"
ORIGIN = "ASIA Invoice Origin"
INVOICE = "Sales Invoice"
LEDGERS = ("GL Entry", "Stock Ledger Entry", "Payment Ledger Entry",
           "Stock Reservation Entry", "Serial and Batch Bundle")
QUANTITY, RATE, AVAILABLE = 2, 25, 20


@contextmanager
def site_connection(site):
    frappe.init(site=site)
    try:
        if frappe.conf.db_host != "127.0.0.1":
            raise RuntimeError("A job-local database is required.")
        frappe.connect()
        frappe.set_user("Administrator")
        yield
    finally:
        frappe.destroy()


def insert(doctype, **fields):
    return frappe.get_doc({"doctype": doctype, **fields}).insert()


def actor(label, *roles):
    email = f"asia-native-{label}@example.invalid"
    key, secret = secrets.token_hex(12), secrets.token_hex(16)
    user = frappe.get_doc({
        "doctype": "User", "email": email, "first_name": f"ASIA CI {label}",
        "user_type": "System User" if roles else "Website User",
        "send_welcome_email": 0, "api_key": key, "api_secret": secret,
    })
    for role in roles:
        user.append("roles", {"role": role})
    user.insert()
    return email, f"token {key}:{secret}"


def seed_fixtures(site):
    with site_connection(site):
        # A fresh bench site has not run ERPNext's setup wizard. Use its
        # non-interactive setup to install linked masters, a fiscal year and
        # billing defaults in the same order as a configured site.
        year = date.fromisoformat(nowdate()).year
        setup_complete(frappe._dict(
            company_name="ASIA CI Pharmacy", company_abbr="APH",
            country="India", currency="INR", chart_of_accounts="Standard",
            fy_start_date=date(year, 1, 1).isoformat(),
            fy_end_date=date(year, 12, 31).isoformat(),
        ))
        pharmacy = frappe.get_doc("Company", "ASIA CI Pharmacy")
        clinic = insert("Company", company_name="ASIA CI Clinic", abbr="ACL",
                        default_currency="INR", country="India", chart_of_accounts="Standard",
                        create_chart_of_accounts_based_on="Standard Template")
        warehouse = frappe.db.get_value("Warehouse", {
            "company": pharmacy.name, "is_group": 0, "warehouse_name": frappe._("Stores"),
        }, "name")
        assert warehouse, "The synthetic pharmacy needs the ERPNext Stores warehouse."
        frappe.db.set_single_value("ASIA Integration Settings", {
            "enabled": 1, "enable_rx_handoff": 1, "sharing_policy_approved": 1,
            "clinic_company": clinic.name, "pharmacy_company": pharmacy.name,
            "pharmacy_warehouse": warehouse,
        })
        price_list = frappe.get_doc("Price List", "Standard Selling")
        assert price_list.enabled and price_list.selling and price_list.currency == "INR"
        stock_settings = frappe.get_single("Stock Settings")
        if not stock_settings.enable_serial_and_batch_no_for_item:
            stock_settings.enable_serial_and_batch_no_for_item = 1
            stock_settings.save()
        item = insert("Item", item_code="ASIA-CI-MED", item_name="ASIA CI Medicine",
                      item_group=frappe.db.get_value("Item Group", {"is_group": 0}, "name"),
                      stock_uom="Nos", is_stock_item=1, has_batch_no=1, has_expiry_date=1)
        expiry = str(add_days(nowdate(), 30))
        batch = insert("Batch", batch_id="ASIA-CI-LOT", item=item.name,
                       manufacturing_date=nowdate(), expiry_date=expiry)
        insert("Item Price", item_code=item.name, price_list=price_list.name, uom="Nos",
               price_list_rate=RATE, valid_from=nowdate())
        stock_cases = native_stock.seed_native_stock(insert, pharmacy, clinic, warehouse, item, batch, AVAILABLE, expiry)
        bin_name = frappe.db.get_value("Bin", {"item_code": item.name, "warehouse": warehouse}, "name")
        assert bin_name, "The submitted material receipt must create the Bin."

        customer = insert("Customer", customer_name="ASIA CI Billing Patient", customer_type="Individual",
                          customer_group=frappe.db.get_value("Customer Group", {"is_group": 0}, "name"),
                          territory=frappe.db.get_value("Territory", {"is_group": 0}, "name"))
        gender = frappe.db.get_value("Patient", {"first_name": "ASIA CI Synthetic " + os.environ["GITHUB_RUN_ID"]}, "sex")
        assert gender, "The previously verified source smoke Patient is required."
        patient = insert("Patient", first_name="ASIA CI Billing Patient", sex=gender, customer=customer.name)
        practitioner = insert("Healthcare Practitioner", first_name="ASIA CI Prescriber")
        appointment_type = insert("Appointment Type", appointment_type="ASIA CI Outpatient")

        duration = frappe.db.get_value("Prescription Duration", {"number": 2, "period": "Day"}, "name")
        if not duration:
            duration = insert("Prescription Duration", number=2, period="Day").name
        dosage_form = insert("Dosage Form", dosage_form="ASIA CI Tablet").name

        handoffs = {}
        for label in ("creation", "denial", "concurrent", "rollback"):
            encounter = insert(
                "Patient Encounter", patient=patient.name, company=clinic.name, practitioner=practitioner.name,
                appointment_type=appointment_type.name,
                drug_prescription=[{
                    "drug_code": item.name, "drug_name": item.item_name, "period": duration,
                    "dosage_form": dosage_form, "dosage_by_interval": 1, "interval": 1, "interval_uom": "Day",
                }],
            )
            encounter.submit()
            name = frappe.db.get_value(HANDOFF, {"source_encounter": encounter.name}, "name")
            assert name, "Native encounter submission did not generate a handoff."
            handoff = frappe.get_doc(HANDOFF, name)
            assert handoff.status == "Pending" and len(handoff.items) == 1
            assert handoff.items[0].source_row == encounter.drug_prescription[0].name
            handoffs[label] = (name, handoff.items[0].name)
        # ERPNext checks Item read access inside Sales Invoice validation.
        draft_lookup_role = insert("Role", role_name="ASIA CI Draft Lookup").name
        add_permission("Item", draft_lookup_role, ptype="read")
        add_permission("Account", draft_lookup_role, ptype="select")
        update_permission_property("Account", draft_lookup_role, 0, "read", value=0)
        pharmacist, pharmacist_auth = actor("pharmacist", "ASIA Pharmacist", draft_lookup_role)
        insert("User Permission", user=pharmacist, allow="Item", for_value=item.name,
               apply_to_all_doctypes=0, applicable_for="Item")
        assert frappe.has_permission("Item", "read", doc=item, user=pharmacist)
        unrelated_item = insert("Item", item_code="ASIA-CI-UNRELATED", item_group=item.item_group,
                                stock_uom=item.stock_uom)
        assert not frappe.has_permission("Item", "read", doc=unrelated_item, user=pharmacist)
        # ERPNext checks the party receivable account even for a server-built draft.
        receivable = pharmacy.default_receivable_account
        clinic_receivable = clinic.reload().default_receivable_account
        assert receivable and clinic_receivable and receivable != clinic_receivable
        insert("User Permission", user=pharmacist, allow="Account", for_value=receivable,
               apply_to_all_doctypes=0, applicable_for="Account")
        assert frappe.has_permission("Account", "select", doc=receivable, user=pharmacist)
        assert not frappe.has_permission("Account", "select", doc=clinic_receivable, user=pharmacist)
        for permission in ("read", "create", "write"):
            assert not frappe.has_permission("Account", permission, user=pharmacist)
        for permission in ("create", "write", "submit"):
            assert not frappe.has_permission(INVOICE, permission, user=pharmacist)
        native_stock.grant_batch_lookup(insert, draft_lookup_role, pharmacist,
                                       (batch.name, stock_cases.small, stock_cases.wrong_warehouse, stock_cases.expired))
        _, outsider_auth = actor("outsider")
        scheduler, scheduler_auth = actor("scheduler", "Healthcare Administrator")
        assert frappe.has_permission("Patient Appointment", "create", user=scheduler)
        scheduler_draft = insert(
            "Patient Encounter", patient=patient.name, company=clinic.name,
            practitioner=practitioner.name, appointment_type=appointment_type.name,
        )
        frappe.db.commit()
        return frappe._dict(
            handoffs=handoffs, pharmacist=pharmacist, pharmacist_auth=pharmacist_auth,
            outsider_auth=outsider_auth, clinic=clinic.name, pharmacy=pharmacy.name,
            scheduler_auth=scheduler_auth, scheduler_draft=scheduler_draft.name,
            customer=customer.name, patient=patient.name, item=item.name, batch=batch.name,
            warehouse=warehouse, expiry=expiry, bin_name=bin_name, stock_cases=stock_cases,
        )


def request(site, method, auth, **payload):
    return rpc_request(site, "asia_hms_integration." + method, auth, **payload)


def rpc_request(site, endpoint, auth, **payload):
    response = Client(application).post(
        "/api/method/" + endpoint,
        base_url=f"http://{site}",
        headers={"Authorization": auth, "Accept": "application/json"},
        json=payload,
    )
    return response.status_code, response.get_json(silent=True) or {}


def maria_conflict_code(exc):
    # Frappe chains the native exception; only expose the reviewed numeric codes.
    cause = exc.__cause__
    if cause is not None and cause.args:
        code = cause.args[0]
        if type(code) is int and code in (1020, 1213):
            return code
    return None


def report_draft_error_trace(exc):
    if isinstance(exc, (frappe.PermissionError, frappe.QueryDeadlockError)):
        frames = []
        for frame, lineno in walk_tb(exc.__traceback__):
            module = frame.f_globals.get("__name__", "")
            if module.startswith(("asia_hms_integration.", "erpnext.", "frappe.")):
                frames.append(f"{module}.{frame.f_code.co_name}:{lineno}")
        print(f"Authorized draft {type(exc).__name__} path: " + " -> ".join(frames[-20:]), flush=True)


def required_message(result, label):
    status, payload = result
    if status != 200 or not isinstance(payload.get("message"), dict):
        raise RequiredResponseError(result, label)
    return payload["message"]


def run_independent_cases(cases):
    """Preserve independent evidence and return a failing result for any failed case."""
    failures = []
    for label, attempt in cases:
        try:
            attempt()
        except Exception as exc:
            if isinstance(exc, RequiredResponseError):
                exc.report()
            kind = "AssertionError" if isinstance(exc, AssertionError) else type(exc).__name__
            allowed = {
                "AssertionError", "AttributeError", "LinkExistsError", "PermissionError",
                "RuntimeError", "TypeError", "ValidationError", "QueryDeadlockError",
            }
            failures.append(f"{label}: {kind if kind in allowed else 'unexpected exception'}")
            print(f"FAIL independent Stage A scenario {failures[-1]}", flush=True)
            locations = []
            for frame, line in walk_tb(exc.__traceback__):
                module = frame.f_globals.get("__name__", "")
                filename = Path(frame.f_code.co_filename).name
                fixture_files = {"native_stage_a_opd_signed_handoff.py", "native_stage_a_stock_edges.py",
                                 "native_stage_a_opd_cancel.py", "native-stage-a-functional.py",
                                  "native_stage_a_ipd_admission.py", "native_stage_a_lab_order_denial.py",
                                 "native_stage_a_identity_decision.py", "native_stage_a_consultation.py",
                                  "native_stage_a_appointment_booking.py", "native_stage_a_patient_creation.py"}
                if module.startswith(("frappe.", "erpnext.", "healthcare.", "asia_hms_integration.")):
                    locations.append(f"{module}.{frame.f_code.co_name}:{line}")
                elif filename in fixture_files:
                    locations.append(f"{filename}:{line}")
            if locations:
                print("Stage A independent failure path: " + " -> ".join(locations[-12:]), flush=True)
    if failures:
        raise AssertionError("Independent Stage A failures: " + ", ".join(failures))


def run(site, deadlock_signal):
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    if (os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
            or os.environ.get("GITHUB_REPOSITORY") != "imranshaik-pro/asia-hms-integration"
            or os.environ.get("GITHUB_REF") != "refs/heads/test/native-stage-a"
            or not re.fullmatch(r"[0-9]+", run_id) or site != f"phase2b-{run_id}.test"):
        raise RuntimeError("Stage A functional acceptance requires the job-owned source site.")
    fixtures = seed_fixtures(site)

    # Exercise native document RPCs with the synthetic scheduling role.
    with site_connection(site):
        scheduler_draft = frappe.get_doc("Patient Encounter", fixtures.scheduler_draft)
        encounter_count = frappe.db.count("Patient Encounter")
        handoff_count = frappe.db.count(HANDOFF)
        original = json.loads(scheduler_draft.as_json())
    new_encounter = {field: original[field] for field in (
        "doctype", "patient", "company", "practitioner", "appointment_type",
    )}
    modified_encounter = {**original, "encounter_time": "00:00:01"}
    for method, document in (("insert", new_encounter), ("save", modified_encounter), ("submit", original)):
        status, payload = rpc_request(site, "frappe.client." + method, fixtures.scheduler_auth, doc=document)
        assert status == 403 and payload.get("exc_type") == "PermissionError", method
        with site_connection(site):
            persisted = frappe.get_doc("Patient Encounter", fixtures.scheduler_draft)
            assert persisted.docstatus == 0
            assert json.loads(persisted.as_json()) == original
            assert frappe.db.count("Patient Encounter") == encounter_count
            assert frappe.db.count(HANDOFF) == handoff_count
    print("PASS OPD-02 synthetic scheduling role denied native encounter insert, save and submit.", flush=True)

    def draft(label, auth=None):
        return request(site, "invoice_draft.prepare_invoice_draft",
                       auth if auth is not None else fixtures.pharmacist_auth,
                       handoff_name=fixtures.handoffs[label][0], demo_acknowledged=1)

    def inventory():
        return ({table: frappe.db.count(table) for table in LEDGERS},
                frappe.db.get_value("Bin", fixtures.bin_name, ["actual_qty", "reserved_qty"]),
                native_stock.available_qty(fixtures.batch, fixtures.warehouse, fixtures.item),
                native_stock.ledger_rows(LEDGERS))

    def review_batch(name, row, batch, expiry):
        return request(site, "batch_review.review_batch_data", fixtures.pharmacist_auth,
                       handoff_name=name,
                       reviews=[{"row_name": row, "batch_no": batch, "observed_expiry": expiry}],
                       review_note="CI batch observation", demo_acknowledged=1)

    def assert_unlinked(label):
        handoff = frappe.get_doc(HANDOFF, fixtures.handoffs[label][0])
        assert not (handoff.draft_sales_invoice or handoff.invoice_snapshot_hash
                    or handoff.invoice_drafted_by or handoff.invoice_tax_review_pending)
        assert frappe.db.count(ORIGIN, {"handoff": handoff.name}) == 0
        assert frappe.db.count(INVOICE, {"remarks": ["like", f"%Source handoff: {handoff.name}.%"]}) == 0

    def assert_owned_draft(label, name):
        handoff = frappe.get_doc(HANDOFF, fixtures.handoffs[label][0])
        invoice = frappe.get_doc(INVOICE, name)
        assert handoff.draft_sales_invoice == name and handoff.invoice_tax_review_pending
        assert handoff.invoice_snapshot_hash and handoff.invoice_drafted_by == fixtures.pharmacist
        assert frappe.db.get_value(ORIGIN, handoff.name, "sales_invoice") == name
        assert frappe.db.count(ORIGIN, {"handoff": handoff.name}) == 1
        assert frappe.db.count(INVOICE, {"remarks": ["like", f"%Source handoff: {handoff.name}.%"]}) == 1
        assert invoice.owner == fixtures.pharmacist and invoice.docstatus == 0
        assert (invoice.company, invoice.customer, invoice.patient) == (
            fixtures.pharmacy, fixtures.customer, fixtures.patient,
        )
        assert invoice_draft.STAGE_A_WARNING in invoice.remarks
        invoice_draft.assert_draft_safety(invoice)
        assert frappe.db.count("Sales Invoice Item", {"parent": name, "parenttype": INVOICE}) == 1
        assert frappe.db.count("Comment", {
            "reference_doctype": HANDOFF,
            "reference_name": handoff.name,
            "comment_type": "Info",
            "content": ["like", f"%Demo draft Sales Invoice {name} prepared for tax review only.%"],
        }) == 1
        assert len(invoice.items) == 1
        row = invoice.items[0]
        assert (row.item_code, row.batch_no, row.warehouse) == (
            fixtures.item, fixtures.batch, fixtures.warehouse,
        )
        assert Decimal(str(row.qty)) == QUANTITY and Decimal(str(row.rate)) == RATE

    with site_connection(site):
        stock_before_denials = inventory()
        assert stock_before_denials[2] == AVAILABLE
        invoice_controller = get_controller(INVOICE)
        handoff_controller = get_controller(HANDOFF)

    for name, row in fixtures.handoffs.values():
        quantity = request(site, "review.confirm_quantities", fixtures.pharmacist_auth, handoff_name=name,
                           quantities=[{"row_name": row, "quantity": QUANTITY}], review_note="CI quantity")
        assert required_message(quantity, "Quantity review")["status"] == "Quantity Reviewed"

    stock_cases = fixtures.stock_cases
    name, row = fixtures.handoffs["creation"]
    handle_batch_exception = frappe.app.handle_exception

    def diagnose_batch_denial(exc):
        if type(exc) is not frappe.ValidationError:
            frames = []
            for frame, lineno in walk_tb(exc.__traceback__):
                module = frame.f_globals.get("__name__", "")
                if module.startswith(("asia_hms_integration.", "erpnext.", "frappe.")):
                    frames.append(f"{module}.{frame.f_code.co_name}:{lineno}")
            print("Unexpected native batch failure path: " + " -> ".join(frames[-20:]), flush=True)
        return handle_batch_exception(exc)

    stock_edges = run_path(str(
        Path(__file__).resolve().parents[1] / "pharmacy-inventory" / "native_stage_a_stock_edges.py"
    ))

    def require_review_denial(scenario, batch, expiry, reason):
        with site_connection(site):
            before = stock_edges["review_snapshot"](name)
        with patch.object(frappe.app, "handle_exception", diagnose_batch_denial):
            result = review_batch(name, row, batch, expiry)
        native_stock.assert_validation_denial(result, reason, scenario)
        with site_connection(site):
            assert stock_edges["review_snapshot"](name) == before
        print(f"PASS native batch denial {scenario}: HTTP 417 ValidationError; matched reason; unchanged handoff and audit.",
              flush=True)

    for scenario, batch, expiry, reason in (
        ("expiry", stock_cases.expired, stock_cases.expired_date, "expires today or has already expired"),
        ("shortage", stock_cases.small, fixtures.expiry, "Insufficient batch stock"),
        ("warehouse", stock_cases.wrong_warehouse, fixtures.expiry, "Insufficient batch stock"),
    ):
        require_review_denial(scenario, batch, expiry, reason)
        with site_connection(site):
            assert frappe.db.get_value(HANDOFF, name, "status") == "Quantity Reviewed"
            assert_unlinked("creation")
            assert inventory() == stock_before_denials

    with site_connection(site):
        reservation_order = native_stock.reserve_stock(insert, fixtures, AVAILABLE + 1, RATE).name
        assert native_stock.available_qty(fixtures.batch, fixtures.warehouse, fixtures.item) == 0
        assert native_stock.available_qty(
            fixtures.batch, fixtures.warehouse, fixtures.item, ignore_reserved_stock=True,
        ) == AVAILABLE
        frappe.db.commit()
        reserved = inventory()
    require_review_denial("reserved", fixtures.batch, fixtures.expiry, "Insufficient batch stock")
    with site_connection(site):
        assert inventory() == reserved
        assert frappe.db.get_value(HANDOFF, name, "status") == "Quantity Reviewed"
        assert_unlinked("creation")
        frappe.get_doc("Sales Order", reservation_order).cancel()
        frappe.db.commit()
        baseline = inventory()
        assert baseline[2] == AVAILABLE

    for name, row in fixtures.handoffs.values():
        result = review_batch(name, row, fixtures.batch, fixtures.expiry)
        assert required_message(result, "Batch review")["status"] == "Batch Data Reviewed"
    with site_connection(site):
        assert inventory() == baseline
    print("PASS native ERPNext stock receipt, batch availability, expiry, shortage, wrong warehouse and reservation checks.",
          flush=True)

    with site_connection(site):
        frappe.db.set_value(HANDOFF, fixtures.handoffs["denial"][0], "pharmacy_company", fixtures.clinic)
        frappe.db.commit()
    for result in (draft("creation", fixtures.outsider_auth), draft("denial")):
        assert result[0] == 403 and result[1].get("exc_type") == "PermissionError"
    with site_connection(site):
        assert_unlinked("creation")
        assert_unlinked("denial")
    print("PASS native role and cross-company permission denials without side effects.", flush=True)

    handle_exception = frappe.app.handle_exception

    def diagnose_authorized_draft(exc):
        report_draft_error_trace(exc)
        return handle_exception(exc)

    with patch.object(frappe.app, "handle_exception", diagnose_authorized_draft):
        created = required_message(draft("creation"), "Authorized draft")
    reused = required_message(draft("creation"), "Idempotent draft")
    with site_connection(site):
        assert inventory() == baseline
    assert created["already_created"] is False and reused["already_created"] is True
    assert created["name"] == reused["name"]
    assert created["tax_review_pending"] and created["submission_blocked"]
    with site_connection(site):
        assert_owned_draft("creation", created["name"])
        invoice = frappe.get_doc(INVOICE, created["name"])
        for permission in ("write", "submit"):
            assert not frappe.has_permission(INVOICE, permission, doc=invoice, user=fixtures.pharmacist)
        try:
            invoice.run_method("before_submit")
        except frappe.PermissionError:
            pass
        else:
            raise AssertionError("The linked draft submission hook did not deny the request.")
        invoice.update_stock = 1
        try:
            invoice.save()
        except frappe.PermissionError:
            pass
        else:
            raise AssertionError("A linked draft allowed a stock-affecting edit.")
        finally:
            frappe.db.rollback()
        assert_owned_draft("creation", created["name"])
    print("PASS linked draft submission hook and stock-edit guard.", flush=True)
    print("PASS one tax-pending stock-neutral draft with stable native invoice and origin ownership.", flush=True)

    observed = []
    add_comment = handoff_controller.add_comment

    def fail_after_link(handoff, *args, **kwargs):
        result = add_comment(handoff, *args, **kwargs)
        if handoff.name == fixtures.handoffs["rollback"][0] and handoff.draft_sales_invoice:
            assert frappe.db.get_value(ORIGIN, handoff.name, "sales_invoice") == handoff.draft_sales_invoice
            observed.append(handoff.draft_sales_invoice)
            frappe.throw("ASIA CI injected failure after invoice, origin, backlink and audit writes")
        return result

    with patch.object(handoff_controller, "add_comment", fail_after_link):
        status, _ = draft("rollback")
    assert status >= 400 and len(observed) == 1
    with site_connection(site):
        assert_unlinked("rollback")
        assert not frappe.db.exists(INVOICE, observed[0])
        assert not frappe.db.exists("Sales Invoice Item", {"parent": observed[0]})
        assert not frappe.db.exists("Comment", {
            "reference_doctype": HANDOFF, "reference_name": fixtures.handoffs["rollback"][0],
            "content": ["like", f"%{observed[0]}%"],
        })
        after_rollback = inventory()
        assert after_rollback == baseline
        invoice = frappe.get_doc(INVOICE, created["name"])
        fa_03 = {
            "sameDraftOnReplay": created["name"] == reused["name"],
            "taxReviewPending": created["tax_review_pending"],
            "docstatus": invoice.docstatus,
            "updateStock": invoice.update_stock,
            "submitDenied": True,  # The denial guard above must have passed.
            "updateStockEditDenied": True,
            "accountingDelta": sum(
                after_rollback[0][table] - baseline[0][table]
                for table in ("GL Entry", "Payment Ledger Entry")
            ),
            "stockDelta": after_rollback[0]["Stock Ledger Entry"] - baseline[0]["Stock Ledger Entry"],
        }
    print("Stage A native case FA-03: " + json.dumps(fa_03, sort_keys=True), flush=True)
    print("PASS linked-draft request rollback left no invoice, item, origin, backlink or audit orphan.", flush=True)
    print("PASS ledger counts and observed aggregate stock stayed unchanged through rollback.", flush=True)

    ownership_tables = (INVOICE, "Sales Invoice Item", ORIGIN)
    with site_connection(site):
        before_contention = {table: frappe.db.count(table) for table in ownership_tables}

    barrier = Barrier(2, timeout=15)

    def compete():
        barrier.wait()
        return draft("concurrent")

    request_session = local()
    execute_cmd = frappe.handler.execute_cmd

    def observe_request_session(cmd):
        # Read connection metadata after authentication and before application locking reads.
        isolation, snapshot_isolation, connection_id = frappe.db.sql(
            "SELECT @@SESSION.transaction_isolation, @@SESSION.innodb_snapshot_isolation, CONNECTION_ID()"
        )[0]
        if isolation in {"READ-UNCOMMITTED", "READ-COMMITTED", "REPEATABLE-READ", "SERIALIZABLE"}:
            request_session.id = int(connection_id)
            print(f"Stage A request session {int(connection_id)} isolation={isolation} "
                  f"snapshot_isolation={int(snapshot_isolation)}", flush=True)
        return execute_cmd(cmd)

    def diagnose_contention(exc):
        if not isinstance(exc, frappe.QueryDeadlockError):
            return diagnose_authorized_draft(exc)

        code = maria_conflict_code(exc)
        session_id = getattr(request_session, "id", None)
        detail = code if code is not None else "unavailable"
        print(f"Stage A MariaDB conflict session={session_id} code={detail}", flush=True)
        if code == 1213 and session_id is not None:
            # Collect an InnoDB report only for the native deadlock code.
            try:
                pending = deadlock_signal.with_suffix(f".{session_id}.tmp")
                pending.write_text(str(session_id), encoding="ascii")
                pending.replace(deadlock_signal)
            except OSError:
                print("Stage A deadlock signal unavailable.", flush=True)
        return diagnose_authorized_draft(exc)

    native_conflicts = []
    lock_prescription = invoice_draft.lock_prescription

    def observe_draft_lock(handoff_name, settings):
        try:
            return lock_prescription(handoff_name, settings)
        except frappe.QueryDeadlockError as exc:
            code = maria_conflict_code(exc)
            if code == 1020:
                native_conflicts.append(getattr(request_session, "id", None))
            raise

    with (patch.object(frappe.app, "handle_exception", diagnose_contention),
          patch.object(frappe.handler, "execute_cmd", observe_request_session),
          patch.object(invoice_draft, "lock_prescription", observe_draft_lock)):
        with ThreadPoolExecutor(max_workers=2) as pool:
            workers = [pool.submit(compete) for _ in range(2)]
            results = [worker.result(timeout=90) for worker in workers]

    with site_connection(site):
        assert inventory() == baseline
    print("PASS ledger counts and observed aggregate stock stayed unchanged under contention.", flush=True)
    attempts = [required_message(result, "Concurrent draft request") for result in results]
    assert len({attempt["name"] for attempt in attempts}) == 1
    assert sorted(attempt["already_created"] for attempt in attempts) == [False, True]
    with site_connection(site):
        assert_owned_draft("concurrent", attempts[0]["name"])
        after_contention = {table: frappe.db.count(table) for table in ownership_tables}
        assert after_contention == {table: count + 1 for table, count in before_contention.items()}
    print("PASS concurrent native requests resolved to one draft and one origin.", flush=True)
    print("Stage A native concurrency evidence: " + json.dumps({
        "http_statuses": [status for status, _ in results],
        "owned_invoices": 1,
        "owned_origins": 1,
        "draft_audit_comments": 1,
        "snapshot_conflict_sessions": native_conflicts,
    }, sort_keys=True), flush=True)


    lab_order = run_path(str(
        Path(__file__).resolve().parents[1] / "laboratory" / "native_stage_a_lab_order.py"
    ))
    native_admission = run_path(str(
        Path(__file__).resolve().parents[1] / "ipd-nursing" / "native_stage_a_ipd_admission.py"
    ))
    inpatient_boundary = run_path(str(
        Path(__file__).resolve().parents[1] / "ipd-nursing" / "native_stage_a_inpatient_boundary.py"
    ))
    admission_session = None

    def verify_admission():
        nonlocal admission_session
        admission_session = native_admission["run"](
            site, fixtures, site_connection, insert, actor, rpc_request, inventory,
        )

    def verify_inpatient_boundary():
        if admission_session is None:
            print("Stage A partial BOUNDARY-01 unavailable: native admission failed.", flush=True)
            return
        admission, auth = admission_session
        inpatient_boundary["run"](
            site, fixtures, admission, auth, site_connection, rpc_request, required_message, inventory,
        )

    lab_denial = run_path(str(
        Path(__file__).resolve().parents[1] / "laboratory" / "native_stage_a_lab_order_denial.py"
    ))
    registration = run_path(str(
        Path(__file__).resolve().parents[1] / "reception-opd" / "native_stage_a_registration_scope.py"
    ))
    identity_decision = run_path(str(
        Path(__file__).resolve().parents[1] / "reception-opd" / "native_stage_a_identity_decision.py"
    ))
    patient_creation = run_path(str(
        Path(__file__).resolve().parents[1] / "reception-opd" / "native_stage_a_patient_creation.py"
    ))
    opd = run_path(str(Path(__file__).resolve().parents[1] / "reception-opd" / "native_stage_a_opd_cancel.py"))
    signed_handoff = run_path(str(
        Path(__file__).resolve().parents[1] / "reception-opd" / "native_stage_a_opd_signed_handoff.py"
    ))
    appointment_booking = run_path(str(
        Path(__file__).resolve().parents[1] / "reception-opd" / "native_stage_a_appointment_booking.py"
    ))
    consultation = run_path(str(Path(__file__).with_name("native_stage_a_consultation.py")))
    snapshot_control = run_path(str(Path(__file__).with_name("native_stage_a_snapshot_control.py")))
    identity_evidence = {}

    def qualify_identity():
        identity_evidence.update(identity_decision["run"](
            site, fixtures, site_connection, insert, actor, rpc_request, required_message,
        ))

    run_independent_cases((
        ("MariaDB snapshot control", partial(snapshot_control["run"], site, site_connection)),
        ("Consultation draft probe", partial(consultation["run"], site, fixtures, site_connection,
                                            insert, actor, rpc_request, required_message, inventory)),
        ("OPD-01", partial(signed_handoff["run"], site, fixtures, site_connection, insert,
                           actor, rpc_request, required_message, inventory)),
        ("APT-01/02 booking", partial(appointment_booking["run"], site, fixtures, site_connection,
                                      insert, actor, rpc_request, required_message, inventory, run_independent_cases)),
        ("REG-03", partial(registration["run"], site, fixtures, site_connection, insert, actor,
                           rpc_request, required_message)),
        ("REG-02 preparation", qualify_identity),
        ("LAB-01", partial(lab_order["run"], site, fixtures, site_connection, insert, actor, rpc_request,
                           required_message, inventory)),
        ("IPD-01", verify_admission),
        ("BOUNDARY-01 probe", verify_inpatient_boundary),
        ("LAB-02-direct", partial(lab_denial["run"], site, fixtures, site_connection, insert,
                                  rpc_request, inventory)),
        ("batch-authorization", partial(
            stock_edges["run_review_edges"], site, fixtures, site_connection, insert, request, rpc_request,
            required_message, native_stock.assert_validation_denial, QUANTITY, inventory,
        )),
        ("PH-05", partial(stock_edges["run_invoice_guards"], site, created["name"], fixtures,
                          site_connection, insert, actor, inventory)),
        ("alternate-UOM", partial(stock_edges["run_uom_receipt"], site, fixtures, site_connection, insert, inventory)),
        ("OPD-03/04/05", partial(opd["run_after_stock"], site, fixtures, site_connection, insert, actor,
                                request, rpc_request, required_message, QUANTITY, inventory, run_independent_cases)),
        ("REG-02 Patient creation pilot", partial(patient_creation["run"], site, fixtures, site_connection,
                                                insert, actor, rpc_request, inventory, identity_evidence)),
    ))


if __name__ == "__main__":
    run(sys.argv[1], Path(sys.argv[2]))
