# claude_desktop

Installs the Claude desktop app (beta) from Anthropic's official apt
repository. See [Claude Desktop on Linux](https://code.claude.com/docs/en/desktop-linux).

## What it does

- Skips everything when the `claude-desktop` command already exists.
- Downloads the signing key and fails unless its fingerprint matches
  `claude_desktop_key_fingerprint`.
- Installs the key to `/usr/share/keyrings/claude-desktop-archive-keyring.asc`.
- Registers the official apt repository with `signed-by`.
- Installs the `claude-desktop` package. `apt upgrade` updates the app later.

Only runs on Debian/Ubuntu (`x86_64` or `aarch64`). The app supports Ubuntu
22.04 or later and Debian 12 or later.
