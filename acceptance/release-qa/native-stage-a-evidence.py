"""Wrap the reviewed native shell and emit a bounded, job-bound record."""

import json
import os
import re
import subprocess


CASES = re.compile(r"^Stage A native case (REG-01|REG-03|FA-03|OPD-01|OPD-03|OPD-04|OPD-05|PH-05|PH-07|LAB-01|IPD-01-v1|APT-01-v1|APT-02-v1|FA-01-v1|REG-02-v1): (\{.*\})$")
SCHEDULING = "PASS OPD-02 synthetic scheduling role denied native encounter insert, save and submit."
WORKFLOW = "imranshaik-pro/asia-hms-integration/.github/workflows/native-stage-a.yml@refs/heads/test/native-stage-a"


def job_identity(env):
    identity = {
        "repository": env.get("GITHUB_REPOSITORY"),
        "workflowRef": env.get("GITHUB_WORKFLOW_REF"),
        "workflowSha": env.get("GITHUB_WORKFLOW_SHA"),
        "runId": env.get("GITHUB_RUN_ID"),
        "attempt": env.get("GITHUB_RUN_ATTEMPT"),
        "job": env.get("GITHUB_JOB"),
        "sha": env.get("GITHUB_SHA"),
        "event": env.get("GITHUB_EVENT_NAME"),
    }
    if (
        identity["repository"] != "imranshaik-pro/asia-hms-integration"
        or identity["workflowRef"] != WORKFLOW
        or not re.fullmatch(r"[a-f0-9]{40}", identity["sha"] or "")
        or identity["workflowSha"] != identity["sha"]
        or not re.fullmatch(r"[1-9][0-9]*", identity["runId"] or "")
        or identity["attempt"] != "1"
        or identity["job"] != "native-stage-a"
        or identity["event"] != "workflow_dispatch"
        or env.get("GITHUB_ACTIONS") != "true"
        or env.get("RUNNER_ENVIRONMENT") != "github-hosted"
    ):
        raise RuntimeError("Native evidence requires the approved synthetic hosted job.")
    return identity


def main():
    identity = job_identity(os.environ)
    records = []
    overflow = False
    with subprocess.Popen(
        ["bash", "acceptance/release-qa/native-stage-a.sh"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
    ) as job:
        for line in job.stdout:
            print(line, end="", flush=True)
            marker = line.rstrip("\r\n")
            if marker == SCHEDULING or CASES.fullmatch(marker):
                if len(records) >= 15 or len(marker) > 4096:
                    overflow = True
                else:
                    records.append(marker)
        status = job.wait()

    if overflow:
        print("Native evidence exceeded the reviewed record bounds.", flush=True)
    else:
        print("Stage A verified evidence v1: " + json.dumps({
            **identity, "exitCode": status, "records": records,
        }, separators=(",", ":"), ensure_ascii=True), flush=True)
    return status if status >= 0 else 128 - status


if __name__ == "__main__":
    raise SystemExit(main())
