"""Print only correlated lock metadata from the disposable MariaDB monitor."""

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


def correlated_deadlock(text, sessions):
    sections = re.split(r"(?m)^-{5,}\s*\n([^\n]+)\n-{5,}\s*$", text)
    try:
        section = sections[sections.index("LATEST DETECTED DEADLOCK") + 1]
    except ValueError:
        return None

    transactions = {}
    slot = None
    relationship = None
    victim = None
    for line in section.splitlines():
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

    if victim not in transactions or len(transactions) < 2:
        return None
    if not sessions.intersection(tx.get("session") for tx in transactions.values()):
        return None
    cycle = list(transactions.values())
    for current, blocker in zip(cycle, cycle[1:] + cycle[:1]):
        current["waits_for_slot"] = blocker["slot"]
    return {"victim_slot": victim, "transactions": cycle}


if __name__ == "__main__":
    sessions = {int(value) for value in Path(sys.argv[1]).read_text(encoding="ascii").split()}
    evidence = correlated_deadlock(sys.stdin.read(), sessions)
    if evidence is None:
        print("Stage A InnoDB evidence unavailable or unrelated to observed request sessions.")
    else:
        print("Stage A InnoDB lock evidence: " + json.dumps(evidence, sort_keys=True))
