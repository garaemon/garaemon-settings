"""Check that the chezmoi modify template for ~/.claude/settings.json enables
the default plugins without clobbering the rest of the file.

Claude Code itself writes permissions and plugin state into settings.json, so
chezmoi must merge into the existing file instead of replacing it.

Each test runs `chezmoi apply` with only chezmoi on PATH. bootstrap.sh applies
the dotfiles before mise installs jq and friends, so the merge must not call
any external command.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest


DOTFILES_DIR = Path(__file__).resolve().parent.parent
SETTINGS_RELATIVE_PATH = Path(".claude") / "settings.json"
PLUGIN_ID = "crit@crit"
DEFAULT_PLUGIN_IDS = [PLUGIN_ID]
DEFAULT_MARKETPLACES = {
    "crit": "tomasz-tomczyk/crit",
}
RETIRED_PLUGIN_ID = "i-have-adhd@i-have-adhd"
RETIRED_MARKETPLACE_NAME = "i-have-adhd"

CHEZMOI_PATH = shutil.which("chezmoi")

pytestmark = pytest.mark.skipif(
    CHEZMOI_PATH is None, reason="applying the template needs chezmoi"
)


def run_chezmoi_apply(tmp_path, existing_settings_text):
    """Applies the template to a scratch home and returns the process and path.

    Pass None to leave settings.json absent, as on a fresh machine.
    """
    # pytestmark skips this module when chezmoi is missing.
    assert CHEZMOI_PATH is not None
    home_dir = tmp_path / "home"
    settings_path = home_dir / SETTINGS_RELATIVE_PATH
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    if existing_settings_text is not None:
        settings_path.write_text(existing_settings_text)
    completed_process = subprocess.run(
        [
            CHEZMOI_PATH,
            "apply",
            "--no-tty",
            f"--source={DOTFILES_DIR}",
            f"--destination={home_dir}",
            f"--cache={tmp_path / 'cache'}",
            str(settings_path),
        ],
        env={"HOME": str(home_dir), "PATH": str(Path(CHEZMOI_PATH).parent)},
        capture_output=True,
        text=True,
        check=False,
    )
    return completed_process, settings_path


@pytest.fixture
def apply_settings_template(tmp_path):
    def apply_settings(existing_settings_text):
        completed_process, settings_path = run_chezmoi_apply(
            tmp_path, existing_settings_text
        )
        assert completed_process.returncode == 0, completed_process.stderr
        return json.loads(settings_path.read_text())

    return apply_settings


@pytest.mark.parametrize("plugin_id", DEFAULT_PLUGIN_IDS)
def test_should_enable_plugin_when_settings_are_empty(
    apply_settings_template, plugin_id
):
    merged = apply_settings_template("")

    assert merged["enabledPlugins"][plugin_id] is True


def test_should_enable_plugin_when_settings_file_is_missing(apply_settings_template):
    merged = apply_settings_template(None)

    assert merged["enabledPlugins"][PLUGIN_ID] is True


def test_should_enable_plugin_when_settings_are_whitespace(apply_settings_template):
    merged = apply_settings_template("\n  \n")

    assert merged["enabledPlugins"][PLUGIN_ID] is True


@pytest.mark.parametrize(
    ("marketplace_name", "marketplace_repo"), DEFAULT_MARKETPLACES.items()
)
def test_should_register_marketplace_when_settings_are_empty(
    apply_settings_template, marketplace_name, marketplace_repo
):
    merged = apply_settings_template("")

    source = merged["extraKnownMarketplaces"][marketplace_name]["source"]
    assert source == {"source": "github", "repo": marketplace_repo}


def test_should_keep_unrelated_keys_when_settings_exist(apply_settings_template):
    existing = json.dumps({"permissions": {"allow": ["Bash(ls:*)"]}, "model": "opus"})

    merged = apply_settings_template(existing)

    assert merged["permissions"] == {"allow": ["Bash(ls:*)"]}
    assert merged["model"] == "opus"


def test_should_keep_other_plugins_when_settings_exist(apply_settings_template):
    existing = json.dumps({"enabledPlugins": {"other@market": True}})

    merged = apply_settings_template(existing)

    assert merged["enabledPlugins"]["other@market"] is True
    assert merged["enabledPlugins"][PLUGIN_ID] is True


def test_should_remove_retired_plugin_when_previously_enabled(apply_settings_template):
    existing = json.dumps({"enabledPlugins": {RETIRED_PLUGIN_ID: True}})

    merged = apply_settings_template(existing)

    assert RETIRED_PLUGIN_ID not in merged["enabledPlugins"]


def test_should_remove_retired_marketplace_when_previously_registered(
    apply_settings_template,
):
    retired_source = {"source": {"source": "github", "repo": "ayghri/i-have-adhd"}}
    existing = json.dumps(
        {"extraKnownMarketplaces": {RETIRED_MARKETPLACE_NAME: retired_source}}
    )

    merged = apply_settings_template(existing)

    assert RETIRED_MARKETPLACE_NAME not in merged["extraKnownMarketplaces"]


def test_should_be_idempotent_when_applied_twice(apply_settings_template):
    once = apply_settings_template("")

    twice = apply_settings_template(json.dumps(once))

    assert twice == once


def test_should_keep_settings_untouched_when_json_is_malformed(tmp_path):
    malformed_settings = '{"model": "opus",'

    _, settings_path = run_chezmoi_apply(tmp_path, malformed_settings)

    assert settings_path.read_text() == malformed_settings


def test_should_fail_when_json_is_malformed(tmp_path):
    completed_process, _ = run_chezmoi_apply(tmp_path, '{"model": "opus",')

    assert completed_process.returncode != 0


WORKLOG_HOOK_COMMAND = "$HOME/.claude/hooks/claude_worklog.py"


def list_session_end_commands(settings):
    return [
        hook["command"]
        for group in settings.get("hooks", {}).get("SessionEnd", [])
        for hook in group.get("hooks", [])
    ]


def test_should_register_worklog_hook_when_settings_are_empty(apply_settings_template):
    merged = apply_settings_template("")

    assert list_session_end_commands(merged) == [WORKLOG_HOOK_COMMAND]


def test_should_keep_other_session_end_hooks_when_registering_worklog(apply_settings_template):
    other_group = {"hooks": [{"type": "command", "command": "other-hook"}]}
    existing = json.dumps({"hooks": {"SessionEnd": [other_group]}})

    merged = apply_settings_template(existing)

    assert list_session_end_commands(merged) == ["other-hook", WORKLOG_HOOK_COMMAND]


def test_should_not_duplicate_worklog_hook_when_already_registered(apply_settings_template):
    worklog_group = {"hooks": [{"type": "command", "command": WORKLOG_HOOK_COMMAND}]}
    existing = json.dumps({"hooks": {"SessionEnd": [worklog_group]}})

    merged = apply_settings_template(existing)

    assert list_session_end_commands(merged) == [WORKLOG_HOOK_COMMAND]


def test_should_keep_other_hook_events_when_registering_worklog(apply_settings_template):
    stop_groups = [{"hooks": [{"type": "command", "command": "stop-hook"}]}]
    existing = json.dumps({"hooks": {"Stop": stop_groups}})

    merged = apply_settings_template(existing)

    assert merged["hooks"]["Stop"] == stop_groups
