stage_a_app_list() {
  printf '%s\n' frappe erpnext healthcare asia_hms_integration
}

initialize_stage_a_apps() {
  stage_a_app_list > "$1"
}

validate_stage_a_apps() {
  if ! cmp -s -- "$1" <(stage_a_app_list); then
    printf '%s\n' 'Unexpected Stage A app list; refusing to create a site.' >&2
    return 1
  fi
}
