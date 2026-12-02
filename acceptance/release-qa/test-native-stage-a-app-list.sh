#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/native-stage-a-app-list.sh"

app_file=$(mktemp)
trap 'rm -f -- "$app_file"' EXIT

# Bench can write its initial app without the trailing newline.
printf '%s' frappe > "$app_file"
if validate_stage_a_apps "$app_file" 2>/dev/null; then
  printf '%s\n' 'Incomplete app list was accepted.' >&2
  exit 1
fi
initialize_stage_a_apps "$app_file"
compare_expected() {
  cmp -- "$app_file" <(printf 'frappe\nerpnext\nhealthcare\nasia_hms_integration\n')
  validate_stage_a_apps "$app_file"
}
compare_expected
initialize_stage_a_apps "$app_file"
compare_expected
printf '%s\n' 'PASS missing newline, exact app list, validation and idempotence'
