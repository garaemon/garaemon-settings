"""Tests for the dictd role's handling of the Eijiro dictionary.

dictd exits right after it forks when a configured index or data file is
missing. The Eijiro files come from a manual install, so the role must list
the Eijiro database only on hosts that have both files.
"""

import unittest
from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parent.parent
ROLE_DIR = REPO_ROOT / "ansible" / "roles" / "dictd"
DICTD_TASKS = ROLE_DIR / "tasks" / "main.yml"
DICTD_CONF_TEMPLATE = ROLE_DIR / "templates" / "dictd.conf.j2"
EIJIRO_GUARD = "{% if dictd_eijiro_installed | bool %}"


def load_tasks():
    return yaml.safe_load(DICTD_TASKS.read_text())


def find_task_by_module(tasks, module_name):
    return next(task for task in tasks if module_name in task)


class DictdEijiroGuardTest(unittest.TestCase):
    def test_should_open_eijiro_database_only_inside_guard(self):
        template_text = DICTD_CONF_TEMPLATE.read_text()
        guard_index = template_text.index(EIJIRO_GUARD)
        database_index = template_text.index("database eijiro")
        endif_index = template_text.index("{% endif %}", database_index)

        self.assertLess(guard_index, database_index)
        self.assertLess(database_index, endif_index)

    def test_should_require_both_eijiro_files_for_guard(self):
        set_fact_task = find_task_by_module(load_tasks(), "set_fact")

        guard_expression = set_fact_task["set_fact"]["dictd_eijiro_installed"]

        self.assertEqual(
            guard_expression,
            "{{ dictd_eijiro_index.stat.exists and dictd_eijiro_data.stat.exists }}",
        )

    def test_should_install_config_from_template(self):
        template_task = find_task_by_module(load_tasks(), "template")

        self.assertEqual(template_task["template"]["src"], "dictd.conf.j2")


if __name__ == "__main__":
    unittest.main()
