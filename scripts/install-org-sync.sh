#!/bin/bash
set -euo pipefail
# install-org-sync.sh: Run sync-org.sh every five minutes on this machine.
#
# The script registers a launchd agent on macOS and a systemd user timer on
# Linux. Only machines that hold the Org repository need the job, so this
# script runs once per machine instead of shipping with the dotfiles.
# Running it again rewrites the job and reloads it.

readonly sync_interval_seconds=300
readonly launchd_label="com.github.garaemon.org-sync"
readonly systemd_unit="org-sync"

show_help() {
  cat << 'EOF'
Usage: scripts/install-org-sync.sh [OPTIONS]

Register a job that runs scripts/sync-org.sh every five minutes: a launchd
agent on macOS, or a systemd user timer on Linux.

Options:
  --org-dir DIR   Org repository (default: $ORG_DIR or
                  ~/ghq/github.com/garaemon/org)
  -h, --help      Show this help message
EOF
}

install_launch_agent() {
  local sync_script="$1" org_dir="$2"
  local agents_dir="$HOME/Library/LaunchAgents"
  local plist_path="$agents_dir/$launchd_label.plist"
  local log_path="$HOME/Library/Logs/org-sync.log"
  mkdir -p "$agents_dir" "$HOME/Library/Logs"
  cat > "$plist_path" << EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$launchd_label</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>$sync_script</string>
    <string>--org-dir</string>
    <string>$org_dir</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
  </dict>
  <key>StartInterval</key>
  <integer>$sync_interval_seconds</integer>
  <key>RunAtLoad</key>
  <true/>
  <key>StandardOutPath</key>
  <string>$log_path</string>
  <key>StandardErrorPath</key>
  <string>$log_path</string>
</dict>
</plist>
EOF
  local domain
  domain="gui/$(id -u)"
  # bootstrap fails while an older copy of the agent is still loaded.
  launchctl bootout "$domain" "$plist_path" 2> /dev/null || true
  launchctl bootstrap "$domain" "$plist_path"
  echo "Loaded $plist_path; log: $log_path"
}

install_systemd_timer() {
  local sync_script="$1" org_dir="$2"
  local unit_dir="$HOME/.config/systemd/user"
  mkdir -p "$unit_dir"
  cat > "$unit_dir/$systemd_unit.service" << EOF
[Unit]
Description=Commit, pull, and push the Org repository
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/bin/bash $sync_script --org-dir $org_dir
EOF
  cat > "$unit_dir/$systemd_unit.timer" << EOF
[Unit]
Description=Sync the Org repository every five minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=$((sync_interval_seconds / 60))min
Unit=$systemd_unit.service

[Install]
WantedBy=timers.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now "$systemd_unit.timer"
  echo "Enabled $systemd_unit.timer; log: journalctl --user -u $systemd_unit"
}

main() {
  local org_dir="${ORG_DIR:-$HOME/ghq/github.com/garaemon/org}"
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --org-dir) org_dir="$2"; shift 2 ;;
      -h|--help) show_help; exit 0 ;;
      *) show_help >&2; exit 1 ;;
    esac
  done
  local absolute_org_dir sync_script
  absolute_org_dir="$(cd "$org_dir" && pwd)"
  sync_script="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/sync-org.sh"

  case "$(uname -s)" in
    Darwin) install_launch_agent "$sync_script" "$absolute_org_dir" ;;
    Linux) install_systemd_timer "$sync_script" "$absolute_org_dir" ;;
    *) echo "Error: unsupported platform $(uname -s)" >&2; exit 1 ;;
  esac
}

main "$@"
