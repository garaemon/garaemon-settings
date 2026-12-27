# -*- mode: shell-script -*-
# -*- coding: utf-8 -*-
# Send URLs from an SSH session to the browser of the local machine.
# See the ssh-browser section in the dotfiles README.

() {
  local shim_directory="$HOME/.local/libexec/ssh-browser/shims"
  # The shims must come before /usr/bin to shadow the real open and xdg-open.
  # They run the real command outside an SSH session.
  if [[ ":$PATH:" != *":$shim_directory:"* ]]; then
    export PATH="$shim_directory:$PATH"
  fi
  # Keep an existing BROWSER, because the VS Code terminal sets its own helper.
  if [[ -z "$BROWSER" ]]; then
    local shim
    for shim in "$shim_directory"/{open,xdg-open}; do
      if [[ -x "$shim" ]]; then
        export BROWSER="$shim"
      fi
    done
  fi
}
