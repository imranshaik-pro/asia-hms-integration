#!/usr/bin/env bash
set -euo pipefail

test "${GITHUB_ACTIONS:-}" = true
test "${RUNNER_ENVIRONMENT:-}" = github-hosted
test "${GITHUB_REPOSITORY:-}" = imranshaik-pro/asia-hms-integration
test "${GITHUB_REF:-}" = refs/heads/test/native-stage-a
test "${GITHUB_RUN_ATTEMPT:-}" = 1

source_tree=$GITHUB_WORKSPACE
source "$source_tree/acceptance/release-qa/native-stage-a-app-list.sh"
scratch=$(mktemp -d "$RUNNER_TEMP/asia-stage-a.XXXXXXXX")
db="asia-db-${GITHUB_RUN_ID}"
redis="asia-redis-${GITHUB_RUN_ID}"
source_site="phase2b-${GITHUB_RUN_ID}.test"
restore_site="phase2b-${GITHUB_RUN_ID}-restore.test"

cd "$source_tree"
test "$(git rev-parse HEAD)" = "$GITHUB_SHA"
python -I -B -S acceptance/release-qa/run-r15-regression.py
mkdir "$scratch/asia_hms_integration"
git archive HEAD | tar -x -C "$scratch/asia_hms_integration"
test ! -e "$scratch/asia_hms_integration/asia_hms_integration/invoice_draft.py.bak-before-admin-switch-removal"

checkout_pin() {
  local name=$1 repo=$2 sha=$3
  git init -q "$scratch/$name"
  git -C "$scratch/$name" fetch -q --depth=1 "https://github.com/$repo.git" "$sha"
  test "$(git -C "$scratch/$name" rev-parse FETCH_HEAD)" = "$sha"
  git -C "$scratch/$name" checkout -q -b pinned "$sha"
}
checkout_pin frappe frappe/frappe 2fcb9397a1f1da353b21e53d2f97ec56653acd02
checkout_pin erpnext frappe/erpnext ade850bbd6a7412e9994a9637d2c5c713771632a
checkout_pin healthcare earthians/marley dda107b26e3a0fe1dbd65c7257371235de054a04
checkout_pin bench-cli frappe/bench c2d00b6d3ea40b0337ec80448a4f215d40763a3b

sudo apt-get install -y --no-install-recommends mariadb-client libmariadb-dev-compat redis-tools
python -m venv "$scratch/tools"
"$scratch/tools/bin/pip" install --disable-pip-version-check "$scratch/bench-cli" uv==0.9.11
export PATH="$scratch/tools/bin:$PATH"
npm install --prefix "$scratch/node-tools" --no-audit --no-fund yarn@1.22.22
export PATH="$scratch/node-tools/node_modules/.bin:$PATH"
cd "$scratch"
bench init --skip-assets --skip-redis-config-generation --no-backups \
  --python "$(command -v python)" --frappe-path "file://$scratch/frappe" --frappe-branch pinned workspace
cd workspace
test "$(git -C apps/frappe rev-parse HEAD)" = 2fcb9397a1f1da353b21e53d2f97ec56653acd02
ln -s "$scratch/erpnext" apps/erpnext
ln -s "$scratch/healthcare" apps/healthcare
ln -s "$scratch/asia_hms_integration" apps/asia_hms_integration
uv pip install --python env/bin/python -e apps/erpnext -e apps/healthcare -e apps/asia_hms_integration
initialize_stage_a_apps sites/apps.txt

db_password=$(openssl rand -hex 24)
admin_password=$(openssl rand -hex 24)
printf '::add-mask::%s\n' "$db_password" "$admin_password"
# Keep the disposable engine's raw output on container-local tmpfs only.
docker run --detach --name "$db" --publish 127.0.0.1::3306 \
  --log-driver none --tmpfs /run/asia-diagnostics:rw,noexec,nosuid,nodev,mode=0700,size=8m \
  --entrypoint /bin/sh \
  --env "MARIADB_ROOT_PASSWORD=$db_password" --env 'MARIADB_ROOT_HOST=%' \
  mariadb:11.8@sha256:73c35e8483b56390cc98f8d6d9840244bd03c929aea7109490641b9389a18088 \
  -c '(umask 077; : >/run/asia-diagnostics/mariadb.err) && exec /usr/local/bin/docker-entrypoint.sh "$@" >>/run/asia-diagnostics/mariadb.err 2>&1' asia-mariadb \
  mariadbd --character-set-server=utf8mb4 --collation-server=utf8mb4_unicode_ci \
  --skip-log-error --innodb-print-all-deadlocks=ON --innodb-deadlock-report=FULL >/dev/null
docker run --detach --name "$redis" --publish 127.0.0.1::6379 \
  redis:6.2-alpine@sha256:3f9c6e23ed6bea3b41d0ef709fc164c1a0b7c00d5a21a60e0e9c33ada5496881 >/dev/null
db_port=$(docker port "$db" 3306/tcp | cut -d: -f2)
redis_port=$(docker port "$redis" 6379/tcp | cut -d: -f2)
export MYSQL_PWD="$db_password"
timeout 90 bash -c 'until mariadb --protocol=TCP -h 127.0.0.1 -P "$1" -u root -Nse "SELECT 1" >/dev/null 2>&1; do sleep 2; done' _ "$db_port"
timeout 30 bash -c 'until [[ $(redis-cli -h 127.0.0.1 -p "$1" ping 2>/dev/null) == PONG ]]; do sleep 1; done' _ "$redis_port"
mariadb --protocol=TCP -h 127.0.0.1 -P "$db_port" -u root -Nse 'SELECT VERSION()'
# Fail closed before sending requests if the expected private logging path is unavailable.
test "$(docker inspect --format '{{.HostConfig.LogConfig.Type}}' "$db")" = none
docker exec "$db" test -s /run/asia-diagnostics/mariadb.err
test "$(docker exec "$db" stat -c %a /run/asia-diagnostics/mariadb.err)" = 600
test "$(mariadb --protocol=TCP -h 127.0.0.1 -P "$db_port" -u root -Nse \
  "SELECT @@GLOBAL.innodb_print_all_deadlocks = 1 AND @@GLOBAL.innodb_deadlock_report = 'FULL' AND COALESCE(@@GLOBAL.log_error, '') = ''")" = 1
unset MYSQL_PWD
for key in redis_cache redis_queue redis_socketio; do
  bench set-config -g "$key" "redis://127.0.0.1:$redis_port"
done
new_site() {
  validate_stage_a_apps sites/apps.txt || return 1
  bench new-site "$@" --db-host 127.0.0.1 --db-port "$db_port" \
    --db-root-username root --db-root-password "$db_password" --admin-password "$admin_password"
}
new_site "$source_site" --install-app erpnext --install-app healthcare --install-app asia_hms_integration
for site in "$source_site" "$restore_site"; do
  if [[ "$site" == "$restore_site" ]]; then
    bench --site "$source_site" backup
    shopt -s nullglob
    backups=(sites/"$source_site"/private/backups/*-database.sql.gz)
    test "${#backups[@]}" -eq 1
    gzip -t "${backups[0]}"
    sha256sum "${backups[0]}"
    new_site "$restore_site"
    env/bin/python - "$source_site" "$restore_site" "$db_port" <<'PY'
import json
import sys
from pathlib import Path

source, target = [
    json.loads((Path("sites") / site / "site_config.json").read_text(encoding="utf-8"))
    for site in sys.argv[1:3]
]
if (source["db_name"] == target["db_name"]
        or any(config["db_host"] != "127.0.0.1" or int(config["db_port"]) != int(sys.argv[3])
               for config in (source, target))):
    raise SystemExit("Restore requires a distinct database on the job-local service.")
PY
    bench --site "$restore_site" restore "$(realpath "${backups[0]}")" \
      --db-root-username root --db-root-password "$db_password" --admin-password "$admin_password"
  fi
  (cd sites && ../env/bin/python -B "$source_tree/acceptance/release-qa/native-stage-a-smoke.py" "$site")
done

bench_python="$PWD/env/bin/python"
deadlock_signal="$scratch/deadlock-victim"
functional_done="$scratch/functional-done"

observe_deadlock() {
  until [[ -s "$deadlock_signal" || -e "$functional_done" ]]; do
    sleep 0.05
  done
  [[ -s "$deadlock_signal" ]] || return 0
  # Stream the private error log directly to the sanitizer before teardown.
  if ! timeout 10 docker exec "$db" cat /run/asia-diagnostics/mariadb.err 2>/dev/null |
      "$bench_python" -I -B -S "$source_tree/acceptance/release-qa/native-stage-a-deadlock.py" "$deadlock_signal"; then
    printf '%s\n' 'Stage A InnoDB private-log read or parser failed.'
  fi
}
observe_deadlock &
observer_pid=$!

functional_status=0
(cd sites && "$bench_python" -B "$source_tree/acceptance/release-qa/native-stage-a-functional.py" \
  "$source_site" "$deadlock_signal") || functional_status=$?
if ! touch "$functional_done"; then
  kill "$observer_pid" 2>/dev/null || true
fi
wait "$observer_pid" || printf '%s\n' 'Stage A InnoDB observer failed.'
restore_reconciliation_status=0
(cd sites && "$bench_python" -B "$source_tree/acceptance/pharmacy-inventory/native_stage_a_restore_reconciliation.py" \
  "$source_site" "$restore_site" "$db_port") || restore_reconciliation_status=$?
if (( functional_status != 0 )); then
  exit "$functional_status"
fi
exit "$restore_reconciliation_status"
