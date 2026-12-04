# Stage 119 synthetic OCI probe decision

Approve preparation of a single, manually dispatched synthetic OCI probe in the existing public repository once the input record below is complete. The proposed runner is GitHub-hosted standard x64 `ubuntu-24.04`. Use the existing reviewed workflow path, with a mutually exclusive probe job and no change to the native test job's inputs or behavior. Approval to prepare a workflow does not authorize registration, publication, dispatch, artifact export to storage, or private rehearsal. An unchanged workflow remains the alternative until the dependency and capacity gates are resolved. [Public standard runner and capacity specifications](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)

## Qualification record

The Stage 118 anchor is commit `03c6f81665b831d689ca9129ba578b7d964eb07d`, tree `bb44e3c530de6f3e6383b78cf9f1264344310410`, application subtree `8e1502c3c2fc9d432859472e2d437ba358374bbb`. The R10 lock bytes in the isolated checkout hash to `11391e07ca6d224d35684b993e8f0baec5d0baa10d40db3264a09d469504a2f3`. Bind the final probe SHA and exact Git context separately. The decision documents can advance without changing application source, dependency declarations, or regression locks. Upstream revisions and ten dependency-file hashes remain in the workspace deployment preparation runbook (acceptance/release-qa/r9-stage-a-deployment-preparation.md).

| Input | Evidence and next gate |
| --- | --- |
| Python 3.14 Linux/amd64 | Frappe requires Python 3.14 and pins mysqlclient 2.2.7. Public package metadata lists Windows wheels and the sdist, with no Linux wheel. Pin sdist SHA-256 `24ae22b59416d5fcce7e99c9d37548350b4565baac82f95e149cac6ce4163845` and produce a target wheel with pinned compiler, pkg-config, MariaDB client headers and matching runtime library. Resolve the full platform graph jointly for Frappe, ERPNext, Marley, Bench and ASIA. Keep build and runtime wheels in separately hashed inventories. Vendored PyPika at `7ef6e40215d46cd531e8c4e58650b84c11abbd04` has legacy setup metadata, and Gunicorn at `54b59ca884c79dcf04d4882658a32bbaf17e999f` declares setuptools. Include their exact source and backend closures alongside Flit/Hatchling for other roots as required. Pin the wheels and hash-check an offline install plus `pip check`. Frappe's VCS direct references need an explicit reviewed offline wheel mapping or reproducibly pinned packaging overlay. Do not let pip re-fetch the repositories during replay. |
| Marley JavaScript | The pinned source declares an absent root `frappe-ui` workspace and the portal asks the registry for `frappe-ui@^0.1.176`. A read-only download of registry `frappe-ui@0.1.176` verified npm integrity `sha512-DQ7CxXdXr2cSnrSfiPem2WbbFEHfmoyU75k2uF8w1UQq+VLTLDnC7zsH2vS1sZqOXWOVXgy8GQ7jOq1nwGm5eA==` and SHA-256 `4ba7e22b881ac560416261ef119c0267fefe71352b850201360bd5183bf8762a`. This provides one portal candidate input. Decide the actual root workspace source separately. Generate and review root and portal locks in a clean copy, hash the cache, freeze both installs, and make the nested postinstall explicitly consume the reviewed offline portal lock. Replay dependency installation offline before running reviewed lifecycle/build scripts. No package install or package scripts ran during the Stage 119 check. |
| Toolchain and base | Keep the recorded CPython source, Node 24.13.0 Linux x64, Yarn Classic 1.22.22 and uv 0.9.11 archive pins. The proposed Python slim-trixie Linux amd64 child is `sha256:080b4f1282edb604b21e61dfca35d1d215ed6cd1c17de27ccfc34e6fadc4ee49`. Verify the resulting interpreter identity, libc and client-library ABI, apt snapshot and package hashes, and PDF renderer compatibility. Existing MariaDB/Redis digests are acceptance pins. The public Docker registry returned BuildKit v0.25.2 Linux amd64 child `sha256:72bda77240181301a0d5ee57d39fa58e4aabd7eff26f81bbf108088caf810f05`. Review this builder image, its compatible driver and the frontend digest before selecting it. No layers were pulled or run. |
| Frozen recipe | Hash the canonical relative-path input manifest, including candidate Git revision/tree, recipe, Dockerfile frontend, source archives, wheelhouse, JS cache, apt indexes/packages, renderer, toolchains, base and builder configuration. Reject duplicates, missing files and extra files in the synthetic context. Use immutable inputs and `SOURCE_DATE_EPOCH` from the reviewed commit. No runtime resolution, package upgrades, writable dependency cache, secrets or local host context. Compare exports from clean builder instances with an OCI exporter that rewrites layer timestamps. |

[PyPI release metadata](https://pypi.org/pypi/mysqlclient/2.2.7/json) · [Pinned Frappe manifest](https://github.com/frappe/frappe/blob/2fcb9397a1f1da353b21e53d2f97ec56653acd02/pyproject.toml) · [Pinned PyPika source](https://github.com/frappe/pypika/tree/7ef6e40215d46cd531e8c4e58650b84c11abbd04) · [Pinned Gunicorn backend](https://github.com/frappe/gunicorn/blob/54b59ca884c79dcf04d4882658a32bbaf17e999f/pyproject.toml) · [npm package metadata](https://registry.npmjs.org/frappe-ui/0.1.176) · [BuildKit OCI exporter options](https://github.com/moby/buildkit/tree/v0.25.2#output)

## Exact workflow proposal for review

Use the already registered workflow path only after checking the registration and collector binding. Add optional dispatch input `probe_manifest_sha256` (type string, default empty). Leave the existing native job guard, approval token and commands unchanged. Add a second job whose distinct approval token prevents the jobs from running together. Recheck the provenance collector's workflow-identity rules and regression tests before any workflow file is changed, and preserve previous accepted workflow hashes for historical attribution. The reviewed probe script must be pinned by the checked-out SHA. The optional manifest input binds the bytes of the independently approved build-input manifest to the run.

```yaml
synthetic-oci-probe:
  if: >-
    github.repository == 'imranshaik-pro/asia-hms-integration' &&
    github.ref == 'refs/heads/test/native-stage-a' &&
    github.event_name == 'workflow_dispatch' &&
    github.run_attempt == '1' &&
    github.sha == inputs.expected_sha &&
    inputs.approval == 'APPROVED_SYNTHETIC_OCI_PROBE' &&
    inputs.probe_manifest_sha256 != ''
  runs-on: ubuntu-24.04
  timeout-minutes: 55
  permissions:
    contents: read
  steps:
    - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683
      with:
        ref: ${{ github.sha }}
        persist-credentials: false
    - name: Compare two synthetic OCI exports
      shell: bash
      env:
        APPROVED_SHA: ${{ inputs.expected_sha }}
        APPROVED_MANIFEST_SHA: ${{ inputs.probe_manifest_sha256 }}
      run: timeout --kill-after=30s 50m bash acceptance/release-qa/run-synthetic-oci-probe.sh
```

The reviewed script should require x86-64, at least four CPUs, 12 GiB available RAM and 20 GiB free for shared Docker and scratch, or distinct 12 GiB Docker and 8 GiB scratch filesystem floors. Check actual mount identity and approved estimated peak. Fail if the standard runner cannot fit the input/output budget. Cap each BuildKit container at 3 CPUs, 8 GiB RAM and 8 GiB RAM plus swap total. Set worker `max-parallelism=2` in a hashed BuildKit configuration and perform the builds sequentially. Start each clean builder with the exact approved image using the docker-container driver. Reserve 20 minutes per build, bound the whole job, use two local OCI archives in a unique scratch directory, and fail before the second build if measured use exceeds the disk budget. No larger runners, services, application ports, uploads, cache publication, registry writes, private inputs, credentials or patient data. Public image/frontend and verified input acquisition, if any, is confined to approved digests before replay. Build instructions use `--network=none` and consume only verified inputs. This setting governs RUN instructions, so the reviewed Dockerfile and BuildKit frontend/base sources must independently prohibit unapproved remote context or image fetches.

After manifest, checkout, context inventory and builder-image validation, execute this command shape once per isolated builder. The shell variables identify validated local paths and reviewed digests. Pass the reviewed commit timestamp as an epoch.

```bash
timeout --kill-after=30s 20m docker buildx build \
  --builder "$builder" --platform linux/amd64 --no-cache --network none \
  --provenance=false --sbom=false \
  --build-arg "SOURCE_DATE_EPOCH=$source_date_epoch" \
  --label "org.opencontainers.image.revision=$APPROVED_SHA" \
  --label "org.opencontainers.image.base.name=$base" \
  --label "org.asia-hms.source-manifest.sha256=$APPROVED_MANIFEST_SHA" \
  --output "type=oci,dest=$archive,rewrite-timestamp=true" \
  --file "$recipe" "$context"

python3 -B acceptance/release-qa/verify_stage_a_oci.py \
  "$archive_one" "$archive_two" --architecture amd64 --revision "$APPROVED_SHA" \
  --source-manifest "$APPROVED_MANIFEST_SHA" --base "$base"
```

The verifier must pass layer/blob hash closure and require the same image-manifest digest and reviewed config labels. Record only approved revisions/digests, elapsed time, bytes and peak disk demand. Compare independent exports with matching runtime checks and separately retain reviewed SBOM/provenance for eventual releases. End the probe on mismatch, capacity failure or timeout. Remove only builder/scratch resources created by that job with ownership checks and let the hosted VM expire. Prevent repeat dispatch absent new authorization. A passing probe qualifies the synthetic replay in that environment. A private release still needs a dedicated authorized Linux x64 Docker context, qualified space for both images/archives, builder and dependency caches plus backups, restricted encrypted storage and private retrieval for artifacts/evidence, an isolated rehearsal database and network, and backup/restore validation. No public runner receives deployment data.

## Decision and hours

Approve the proposed frozen-input synthetic probe preparation, or defer a probe until a private isolated builder is identified. Native functional workflows remain independently reviewable. Permit a dispatch only after separately approving the final workflow SHA, closure manifest hash, reviewed script/recipe and capacity budget. Reject incomplete closure, missing pins, missing builder capacity, a differing manifest, or provenance errors. Allocate 8–13 engineering hours to wheel/JS closure, base ABI and reviewed recipe, and 7–12 hours to capacity qualification, two clean exports and isolated verification/restore rehearsal. These are estimates within the existing build/rehearsal allowance. Actual builds and independent private rehearsal remain unverified.
