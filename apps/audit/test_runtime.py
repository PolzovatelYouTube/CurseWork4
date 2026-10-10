from contextlib import nullcontext
from unittest.mock import call, patch
from django.core.management import call_command
from django.test import SimpleTestCase


class RuntimePreparationTests(SimpleTestCase):
    def test_database_mode_does_not_collect_static(self):
        with patch("apps.audit.management.commands.prepare_runtime.exclusive_operation", return_value=nullcontext()), patch("apps.audit.management.commands.prepare_runtime.call_command") as execute:
            call_command("prepare_runtime", database_only=True)
        self.assertEqual(execute.call_args_list, [call("migrate", interactive=False), call("seed_roles")])

    def test_failed_migration_does_not_seed_roles(self):
        with patch("apps.audit.management.commands.prepare_runtime.exclusive_operation", return_value=nullcontext()), patch("apps.audit.management.commands.prepare_runtime.call_command", side_effect=RuntimeError("Synthetic migration failure")) as execute:
            with self.assertRaisesMessage(RuntimeError, "Synthetic migration failure"):
                call_command("prepare_runtime", database_only=True)
        execute.assert_called_once_with("migrate", interactive=False)

    def test_default_mode_retains_full_preparation(self):
        with patch("apps.audit.management.commands.prepare_runtime.exclusive_operation", return_value=nullcontext()), patch("apps.audit.management.commands.prepare_runtime.call_command") as execute:
            call_command("prepare_runtime")
        self.assertEqual(execute.call_args_list, [call("migrate", interactive=False), call("collectstatic", interactive=False), call("seed_roles")])
