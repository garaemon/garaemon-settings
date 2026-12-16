#!/bin/bash
set -euo pipefail
# setup-org-deploy-key.sh: Give the Org repository a deploy key of its own.
#
# Background pushes from Emacs fail when the 1Password SSH agent cannot ask
# for approval. This script gives the Org repository a per-machine deploy key
# that lives outside the agent, so pushes work without a prompt.
# Every step is idempotent, so the script is safe to run again.

readonly github_repo="garaemon/org"
readonly host_alias="github-org"
readonly ssh_dir="$HOME/.ssh"
readonly key_file="$ssh_dir/org_deploy_key"
readonly host_config_file="$ssh_dir/org_deploy_config"
readonly ssh_config_file="$ssh_dir/config"
readonly include_line="Include ~/.ssh/org_deploy_config"
readonly remote_url="git@${host_alias}:${github_repo}.git"

show_help() {
  cat << EOF
Usage: scripts/setup-org-deploy-key.sh [OPTIONS]

Create a deploy key for ${github_repo} on this machine, register it on
GitHub with write access, and point the Org repository at it.

Options:
  --org-dir DIR   Org repository (default: \$ORG_DIR or
                  ~/ghq/github.com/${github_repo})
  --skip-verify   Do not test the connection to GitHub at the end
  -h, --help      Show this help message
EOF
}

generate_key_if_missing() {
  if [ -f "$key_file" ]; then
    echo "Key exists: $key_file"
    return
  fi
  mkdir -p "$ssh_dir"
  chmod 700 "$ssh_dir"
  # No passphrase: the key must sign without a prompt from a background job.
  ssh-keygen -q -t ed25519 -N "" -C "org-deploy-$(hostname -s)" -f "$key_file"
  echo "Generated key: $key_file"
}

register_deploy_key_if_missing() {
  local public_key registered_keys
  public_key="$(cut -d ' ' -f 1,2 "${key_file}.pub")"
  registered_keys="$(gh repo deploy-key list --repo "$github_repo" \
    --json key --jq '.[].key')"
  if grep -qxF "$public_key" <<< "$registered_keys"; then
    echo "Deploy key already registered on $github_repo"
    return
  fi
  gh repo deploy-key add "${key_file}.pub" --repo "$github_repo" \
    --allow-write --title "org-deploy-$(hostname -s)"
  echo "Registered deploy key on $github_repo"
}

write_host_config() {
  # IdentityAgent none keeps ssh away from the 1Password agent, which
  # ~/.ssh/config enables for every host.
  cat > "$host_config_file" << EOF
Host ${host_alias}
  HostName github.com
  User git
  IdentityFile ~/.ssh/org_deploy_key
  IdentitiesOnly yes
  IdentityAgent none
EOF
  chmod 600 "$host_config_file"
}

add_include_if_missing() {
  touch "$ssh_config_file"
  if grep -qxF "$include_line" "$ssh_config_file"; then
    return
  fi
  # ssh keeps the first value it reads for each option, so the alias must
  # come before the first Host or Match block, such as "Host *".
  local updated_config
  updated_config="$(awk -v include_line="$include_line" '
    !inserted && tolower($1) ~ /^(host|match)$/ { print include_line; print ""; inserted = 1 }
    { print }
    END { if (!inserted) print include_line }
  ' "$ssh_config_file")"
  # Rewrite in place to keep the mode and owner of the existing file.
  printf '%s\n' "$updated_config" > "$ssh_config_file"
  echo "Added '$include_line' to $ssh_config_file"
}

point_origin_at_alias() {
  local org_dir="$1"
  git -C "$org_dir" remote set-url origin "$remote_url"
  echo "origin of $org_dir: $remote_url"
}

verify_connection() {
  local org_dir="$1"
  # Empty SSH_AUTH_SOCK proves the push path works without any agent.
  SSH_AUTH_SOCK="" GIT_SSH_COMMAND="ssh -oBatchMode=yes" \
    git -C "$org_dir" ls-remote origin HEAD > /dev/null
  echo "Connected to $github_repo through $host_alias"
}

main() {
  local org_dir="${ORG_DIR:-$HOME/ghq/github.com/$github_repo}"
  local should_verify=true
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --org-dir) org_dir="$2"; shift 2 ;;
      --skip-verify) should_verify=false; shift ;;
      -h|--help) show_help; exit 0 ;;
      *) show_help >&2; exit 1 ;;
    esac
  done
  if ! command -v gh > /dev/null; then
    echo "Error: 'gh' command not found." >&2
    exit 1
  fi

  generate_key_if_missing
  register_deploy_key_if_missing
  write_host_config
  add_include_if_missing
  point_origin_at_alias "$org_dir"
  if [ "$should_verify" = true ]; then
    verify_connection "$org_dir"
  fi
}

main "$@"
