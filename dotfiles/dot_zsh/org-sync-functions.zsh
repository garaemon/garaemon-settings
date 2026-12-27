# -*- mode: shell-script -*-
# Warn about a failed Org sync when a shell starts. scripts/sync_org.py in
# garaemon-settings writes the failure file and removes it once a sync works
# again, so the warning lasts exactly as long as the sync is stuck.

show_org_sync_failure() {
  local failure_marker="${XDG_STATE_HOME:-$HOME/.local/state}/org-sync/failure"
  if [ ! -e "$failure_marker" ]; then
    return 0
  fi
  printf '\033[1;31m[org sync failed]\033[0m %s\n' "$(cat "$failure_marker")"
  printf '  log: ~/Library/Logs/org-sync.log or journalctl --user -u org-sync\n'
}
