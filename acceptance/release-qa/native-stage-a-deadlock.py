"""Print only correlated lock metadata from the disposable MariaDB error log."""

import json
import re
import sys
from pathlib import Path


TABLES = {
    "tabASIA Rx Handoff", "tabASIA Rx Handoff Item", "tabASIA Invoice Origin",
    "tabPatient Encounter", "tabDrug Prescription", "tabSales Invoice",
    "tabSales Invoice Item", "tabSeries", "tabComment", "tabVersion", "tabDocShare",
    "tabUser", "tabSessions", "tabAccount", "tabCustomer", "tabItem",
}
TRANSACTION = re.compile(r"\*{3} \((\d+)\) TRANSACTION:")
TRANSACTION_ID = re.compile(r"TRANSACTION (\d+),")
THREAD_ID = re.compile(r"MariaDB thread id (\d+),|MySQL thread id (\d+),")
LOCK_OWNER = re.compile(r"\btrx id (\d+)\b")
RECORD = re.compile(r"RECORD LOCKS .*? index `?([A-Za-z_][A-Za-z0-9_]{0,63})`? of table ")
TABLE = re.compile(r"(?: of table |^TABLE LOCK table )`[^`\n]+`\.`([^`\n]+)`")
MODE = re.compile(r"\block[_ ]mode (IS|IX|S|X|AUTO-INC)\b")
VICTIM = re.compile(r"\*{3} WE ROLL BACK TRANSACTION \((\d+)\)")


LOG_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z)?\s+\d+ \[Note\] InnoDB:\s*")
EVENT_START = "Transactions deadlock detected, dumping detailed information."


def parse_event(section, victim_session):
    transactions = {}
    slot = None
    relationship = None
    victim = None
    for line in section.splitlines():
        line = LOG_PREFIX.sub("", line).strip()
        if match := TRANSACTION.fullmatch(line):
            slot = int(match[1])
            transactions[slot] = {"slot": slot, "locks": []}
            relationship = None
        elif line == "*** WAITING FOR THIS LOCK TO BE GRANTED:":
            relationship = "waits"
        elif line == "*** CONFLICTING WITH:":
            relationship = "conflicts_with"
        elif match := VICTIM.fullmatch(line):
            victim = int(match[1])
        elif slot in transactions and relationship is None:
            if match := TRANSACTION_ID.match(line):
                transactions[slot]["transaction"] = int(match[1])
            elif match := THREAD_ID.match(line):
                transactions[slot]["session"] = int(match[1] or match[2])
        elif slot in transactions and line.startswith(("RECORD LOCKS ", "TABLE LOCK table ")):
            table = TABLE.search(line)
            mode = MODE.search(line)
            record = RECORD.match(line)
            if not (table and table[1] in TABLES and mode):
                continue
            lock = {"relationship": relationship, "table": table[1], "mode": mode[1]}
            if owner := LOCK_OWNER.search(line):
                lock["owner_transaction"] = int(owner[1])
            if record:
                lock["index"] = record[1]
                if "locks rec but not gap" in line:
                    lock["scope"] = "record"
                elif "locks gap before rec" in line:
                    lock["scope"] = "gap"
                if "insert intention" in line:
                    lock["insert_intention"] = True
            if lock not in transactions[slot]["locks"]:
                transactions[slot]["locks"].append(lock)

    if len(transactions) < 2:
        return "incomplete_cycle", None
    report_sessions = {tx["session"] for tx in transactions.values() if "session" in tx}
    if not report_sessions:
        return "missing_report_session_ids", None
    if victim_session not in report_sessions:
        return "unrelated_request_sessions", None
    cycle = list(transactions.values())
    by_id = {tx["transaction"]: tx for tx in cycle if "transaction" in tx}
    for current in cycle:
        own_id = current.get("transaction")
        requests = {
            (lock["table"], lock.get("index")) for lock in current["locks"]
            if lock["relationship"] == "waits" and lock.get("owner_transaction") == own_id
        }
        current["reported_conflicting_slots"] = sorted({
            by_id[owner]["slot"] for lock in current["locks"]
            if lock["relationship"] == "conflicts_with"
            and (owner := lock.get("owner_transaction")) in by_id and owner != own_id
            and (lock["table"], lock.get("index")) in requests
        })
    reported_victim = transactions.get(victim, {}).get("session")
    if reported_victim != victim_session:
        victim = None
    status = "correlated" if victim is not None else "correlated_victim_slot_unavailable"
    return status, {"victim_session": victim_session, "victim_slot": victim, "transactions": cycle}


def correlated_deadlock(text, victim_session):
    events = []
    for line in text.splitlines():
        if LOG_PREFIX.match(line) and LOG_PREFIX.sub("", line).strip() == EVENT_START:
            events.append([])
        elif events:
            events[-1].append(line)

    if not events:
        return "missing_deadlock_event", None
    outcomes = [parse_event("\n".join(lines), victim_session) for lines in events]
    matches = [(status, data) for status, data in outcomes if data is not None]
    if len(matches) > 1:
        return "ambiguous_victim_events", None
    if matches:
        return matches[0]
    if len(outcomes) == 1:
        return outcomes[0]
    return "no_correlated_event", None


if __name__ == "__main__":
    victim_session = int(Path(sys.argv[1]).read_text(encoding="ascii"))
    status, evidence = correlated_deadlock(sys.stdin.read(), victim_session)
    print("Stage A InnoDB collection status: " + status)
    if evidence is not None:
        print("Stage A InnoDB lock evidence: " + json.dumps(evidence, sort_keys=True))
