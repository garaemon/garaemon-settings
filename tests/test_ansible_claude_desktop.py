"""Tests for the claude_desktop role.

The role registers Anthropic's apt repository, so it must pin the signing key
fingerprint that the official documentation publishes. A key swapped on the
download server would otherwise become trusted for every apt upgrade.
"""

import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
ROLE_DIR = REPO_ROOT / "ansible" / "roles" / "claude_desktop"
CLAUDE_DESKTOP_TASKS = ROLE_DIR / "tasks" / "main.yml"
CLAUDE_DESKTOP_DEFAULTS = ROLE_DIR / "defaults" / "main.yml"
MAIN_PLAYBOOK = REPO_ROOT / "ansible" / "main.yml"
OFFICIAL_KEY_FINGERPRINT = "31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE"
OFFICIAL_REPOSITORY_URL = "https://downloads.claude.ai/claude-desktop/apt/stable"


class ClaudeDesktopRoleTest(unittest.TestCase):
    def test_should_be_listed_in_main_playbook(self):
        self.assertIn("role: claude_desktop", MAIN_PLAYBOOK.read_text())

    def test_should_pin_official_key_fingerprint(self):
        self.assertIn(OFFICIAL_KEY_FINGERPRINT, CLAUDE_DESKTOP_DEFAULTS.read_text())

    def test_should_compare_downloaded_key_with_pinned_fingerprint(self):
        self.assertIn(
            "claude_desktop_key_fingerprint", CLAUDE_DESKTOP_TASKS.read_text()
        )

    def test_should_register_official_repository(self):
        self.assertIn(OFFICIAL_REPOSITORY_URL, CLAUDE_DESKTOP_DEFAULTS.read_text())

    def test_should_install_claude_desktop_package(self):
        self.assertIn("name: claude-desktop", CLAUDE_DESKTOP_TASKS.read_text())


if __name__ == "__main__":
    unittest.main()
