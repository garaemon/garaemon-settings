#!/bin/bash
set -euo pipefail
# sync-org.sh: Commit, pull, and push the Org repository once.
#
# Emacs and coding agents both write to the Org repository on several
# machines. launchd or a systemd timer runs this script every few minutes
# (see install-org-sync.sh), so every write reaches the other machines
# whichever program made it.

readonly lock_name="sync-org.lock"

show_help() {
  cat << 'EOF'
Usage: scripts/sync-org.sh [OPTIONS]

Commit every change in the Org repository, rebase it onto the remote, and
push. A rebase conflict is aborted and reported; resolve it by hand.

Options:
  --org-dir DIR   Org repository (default: $ORG_DIR or
                  ~/ghq/github.com/garaemon/org)
  --no-notify     Do not show a desktop notification on failure
  -h, --help      Show this help message
EOF
}

notify_failure() {
  local message="$1"
  echo "sync-org: $message" >&2
  if [ "$should_notify" != true ]; then
    return
  fi
  if command -v osascript > /dev/null; then
    osascript -e 'on run argv' \
      -e 'display notification (item 1 of argv) with title "Org sync failed"' \
      -e 'end run' "$message" || true
  elif command -v notify-send > /dev/null; then
    notify-send "Org sync failed" "$message" || true
  fi
}

acquire_lock() {
  local lock_dir="$1"
  if mkdir "$lock_dir" 2> /dev/null; then
    echo "$$" > "$lock_dir/pid"
    return 0
  fi
  local holder_pid
  holder_pid="$(cat "$lock_dir/pid" 2> /dev/null || true)"
  if [ -n "$holder_pid" ] && kill -0 "$holder_pid" 2> /dev/null; then
    return 1
  fi
  # The holder died without its EXIT trap, for example on SIGKILL.
  rm -rf "$lock_dir"
  mkdir "$lock_dir"
  echo "$$" > "$lock_dir/pid"
}

commit_local_changes() {
  git add --all
  if git diff --cached --quiet; then
    return
  fi
  git commit --quiet -m \
    "Auto-commit org changes at $(date '+%Y-%m-%d %H:%M:%S') on $(hostname -s)"
}

rebase_onto_remote() {
  local branch="$1"
  git fetch --quiet origin
  if git merge-base --is-ancestor "origin/$branch" HEAD; then
    return
  fi
  if git rebase --quiet "origin/$branch" > /dev/null 2>&1; then
    return
  fi
  git rebase --abort
  notify_failure "conflict with origin/$branch in $(pwd); resolve it by hand"
  return 1
}

push_if_ahead() {
  local branch="$1"
  if [ -z "$(git rev-list "origin/$branch..HEAD")" ]; then
    return
  fi
  git push --quiet origin "HEAD:$branch"
}

sync_repository() {
  local git_dir branch
  git_dir="$(git rev-parse --absolute-git-dir)"
  if [ -e "$git_dir/rebase-merge" ] || [ -e "$git_dir/rebase-apply" ]; then
    notify_failure "a rebase is in progress in $(pwd); finish it by hand"
    return 1
  fi
  # Emacs or a person is running git; the next run picks the changes up.
  if [ -e "$git_dir/index.lock" ]; then
    echo "sync-org: index.lock exists, skipping this run" >&2
    return 0
  fi
  branch="$(git symbolic-ref --quiet --short HEAD)" || {
    notify_failure "HEAD is detached in $(pwd)"
    return 1
  }
  commit_local_changes
  rebase_onto_remote "$branch"
  push_if_ahead "$branch"
}

main() {
  local org_dir="${ORG_DIR:-$HOME/ghq/github.com/garaemon/org}"
  should_notify=true
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --org-dir) org_dir="$2"; shift 2 ;;
      --no-notify) should_notify=false; shift ;;
      -h|--help) show_help; exit 0 ;;
      *) show_help >&2; exit 1 ;;
    esac
  done
  cd "$org_dir"
  # A prompt from git or ssh would hang a job that has no terminal.
  export GIT_TERMINAL_PROMPT=0
  export GIT_SSH_COMMAND="ssh -oBatchMode=yes"

  # Global, not local: the EXIT trap runs after main has returned.
  lock_dir="$(git rev-parse --absolute-git-dir)/$lock_name"
  if ! acquire_lock "$lock_dir"; then
    echo "sync-org: another sync is running, skipping this run" >&2
    exit 0
  fi
  trap 'rm -rf "$lock_dir"' EXIT
  sync_repository
}

main "$@"
