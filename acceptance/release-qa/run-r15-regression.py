"""Run the R15 source lock with isolated, in-memory test suites."""

import hashlib
import importlib.util
import json
import os
import sys
import unittest
import unittest.mock
from pathlib import Path


BLOCKED_ROOTS = {
    "asia_hms_integration", "frappe", "erpnext", "healthcare", "mariadb",
    "pymysql", "MySQLdb", "sqlite3", "_sqlite3", "psycopg", "psycopg2",
}
LEGACY_MODULES = (
    "batch_review_validation", "dispensing_request_validation", "dispensing_stock_validation",
    "handoff_guard", "handoff_policy", "invoice_draft_snapshot", "invoice_draft_validation",
    "review_quantity_validation",
)


class PinnedSources:
    def __init__(self, modules):
        self.modules = modules
        self.packages = {name.rsplit(".", depth)[0] for name in modules
                         for depth in range(1, name.count(".") + 1)}

    def find_spec(self, fullname, path=None, target=None):
        if fullname in self.modules or fullname in self.packages:
            return importlib.util.spec_from_loader(fullname, self, is_package=fullname in self.packages)
        if fullname.split(".", 1)[0] in BLOCKED_ROOTS:
            raise ImportError(f"Unpinned application or database import: {fullname}")
        return None

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        if module.__name__ in self.modules:
            exec(self.modules[module.__name__], module.__dict__)


def restrict_io(event, args):
    if event == "open":
        path, _, flags = args
        writes = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
        if isinstance(path, (str, bytes)) and not flags & writes:
            candidate = Path(os.fsdecode(path)).resolve()
            if candidate in STDLIB_ARCHIVES or (
                candidate.is_relative_to(STDLIB)
                and not {"site-packages", "dist-packages"}.intersection(candidate.parts)
            ):
                return
        raise RuntimeError("File access outside the read-only standard library is blocked")
    if event.startswith((
        "socket.", "subprocess.", "os.exec", "os.spawn", "os.fork", "os.posix_spawn",
        "os.system", "os.remove", "os.rename", "os.mkdir", "os.rmdir", "os.link",
        "os.symlink", "os.chmod", "os.chown", "os.truncate", "os.utime", "ctypes.", "winreg.",
    )):
        raise RuntimeError(f"Blocked operation: {event}")


STDLIB = Path(os.__file__).resolve().parent
STDLIB_ARCHIVES = {Path(entry).resolve() for entry in sys.path if entry.endswith(".zip")}


def run():
    runner = Path(__file__).resolve()
    root = runner.parents[2]
    lock = json.loads(runner.with_name("r15-regression-lock.json").read_text(encoding="utf-8"))
    suites = lock["suites"]
    pins = lock["source_sha256"]
    if (lock["revision"], len(pins), len(suites), sum(suites.values()), lock["expected_tests"]) != (
        "R15", 74, 31, 200, 200
    ):
        raise ValueError("Unexpected R15 lock inventory")
    if sys.version.split()[0] != lock["target_python"] or not (
        sys.flags.isolated and sys.flags.dont_write_bytecode and sys.flags.no_site
    ):
        raise RuntimeError(f"Use CPython {lock['target_python']} with -I -B -S")

    modules = {}
    mismatches = []
    archived_runner = runner.with_name("r8-regression-lock.json")
    if hashlib.sha256(archived_runner.read_bytes()).hexdigest() != lock["r8_lock_sha256"]:
        mismatches.append(archived_runner.name)
    r9_lock = runner.with_name("r9-regression-lock.json")
    # The archived Git blob is LF; Windows may check out this JSON with CRLF.
    r9_bytes = r9_lock.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(r9_bytes).hexdigest() != lock["r9_lock_sha256"]:
        mismatches.append(r9_lock.name)
    r10_lock = runner.with_name("r10-regression-lock.json")
    r10_bytes = r10_lock.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(r10_bytes).hexdigest() != lock["r10_lock_sha256"]:
        mismatches.append(r10_lock.name)
    r11_lock = runner.with_name("r11-regression-lock.json")
    r11_bytes = r11_lock.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(r11_bytes).hexdigest() != lock["r11_lock_sha256"]:
        mismatches.append(r11_lock.name)
    r12_lock = runner.with_name("r12-regression-lock.json")
    r12_bytes = r12_lock.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(r12_bytes).hexdigest() != lock["r12_lock_sha256"]:
        mismatches.append(r12_lock.name)
    r13_lock = runner.with_name("r13-regression-lock.json")
    r13_bytes = r13_lock.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(r13_bytes).hexdigest() != lock["r13_lock_sha256"]:
        mismatches.append(r13_lock.name)
    r14_lock = runner.with_name("r14-regression-lock.json")
    r14_bytes = r14_lock.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(r14_bytes).hexdigest() != lock["r14_lock_sha256"]:
        mismatches.append(r14_lock.name)
    for relative, expected in pins.items():
        path = root / relative
        if not path.is_relative_to(root) or path.suffix != ".py" or path.resolve() != path:
            raise ValueError(f"Invalid pinned source path: {relative}")
        source = path.read_bytes() if path.is_file() else None
        if source is None or hashlib.sha256(source).hexdigest() != expected:
            mismatches.append(relative)
            continue
        parts = path.relative_to(root).with_suffix("").parts
        name = parts[-1] if parts[0] == "tests" else ".".join(parts)
        if name in modules:
            raise ValueError(f"Duplicate pinned import: {name}")
        modules[name] = compile(source, f"<pinned {relative}>", "exec", dont_inherit=True)

    print(f"HashMismatches={len(mismatches)}", flush=True)
    if mismatches:
        raise ValueError("Mismatched sources: " + ", ".join(mismatches))
    if set(suites) != {name for name in modules if name.startswith("test_")}:
        raise ValueError("Pinned test modules differ from suite inventory")
    print(f"CPython {sys.version.split()[0]}. Verified {len(pins)} sources and the R8/R9/R10/R11/R12/R13/R14 locks.", flush=True)

    for name in LEGACY_MODULES:
        modules[name] = modules["asia_hms_integration." + name]
    if any(name in modules or name.split(".", 1)[0] in BLOCKED_ROOTS for name in sys.modules):
        raise RuntimeError("A pinned or blocked module is already loaded")
    loader = PinnedSources(modules)
    sys.meta_path.insert(0, loader)
    sys.addaudithook(restrict_io)
    seen = set()
    executed = failures = errors = skips = other = 0
    for name, count in suites.items():
        with unittest.mock.patch.dict(sys.modules):
            module = __import__(name)
            suite = unittest.defaultTestLoader.loadTestsFromModule(module)
            ids = {test.id() for group in suite for test in group}
            if suite.countTestCases() != count or len(ids) != count or seen.intersection(ids):
                raise ValueError(f"Unexpected test inventory in {name}")
            seen.update(ids)
            print(f"--- {name} ({count}) ---", flush=True)
            result = unittest.TextTestRunner(stream=sys.stdout, verbosity=1).run(suite)
            executed += result.testsRun
            failures += len(result.failures)
            errors += len(result.errors)
            skips += len(result.skipped)
            other += len(result.expectedFailures) + len(result.unexpectedSuccesses)
    status = int(executed != lock["expected_tests"] or bool(failures or errors or skips or other))
    print(f"Suites={len(suites)} Tests={executed} Failures={failures} Errors={errors} "
          f"Skips={skips} Other={other} ExitCode={status}", flush=True)
    return status


if __name__ == "__main__":
    sys.exit(run())
