from io import StringIO
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from api.management.commands.seed_uat_sprint4 import UAT_PASSWORD
from api.models import User


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class SetUatPasswordsTests(TestCase):
    def create_user(self, email: str, password: str) -> User:
        return User.objects.create_user(email=email, password=password, nama=email)

    def run_command(self, **kwargs: object) -> str:
        output = StringIO()
        call_command("set_uat_passwords", stdout=output, **kwargs)
        return output.getvalue()

    def test_updates_only_example_test_accounts(self) -> None:
        uat = self.create_user("u-r01@example.test", "old-password-1")
        other = self.create_user("person@pilah.com", "old-password-2")

        self.run_command()

        uat.refresh_from_db()
        other.refresh_from_db()
        self.assertTrue(uat.check_password(UAT_PASSWORD))
        self.assertTrue(other.check_password("old-password-2"))

    def test_dry_run_reports_without_saving(self) -> None:
        user = self.create_user("u-p1@example.test", "old-password")

        output = self.run_command(dry_run=True)

        user.refresh_from_db()
        self.assertIn("Would update 1 of 1", output)
        self.assertFalse(user.check_password(UAT_PASSWORD))

    def test_accounts_already_using_the_password_are_skipped(self) -> None:
        self.create_user("u-r01@example.test", UAT_PASSWORD)

        output = self.run_command()

        self.assertIn("No @example.test account needs", output)

    def test_invalid_shared_password_is_rejected(self) -> None:
        with patch(
            "api.management.commands.set_uat_passwords.validate_password",
            side_effect=ValidationError("invalid"),
        ):
            with self.assertRaisesMessage(CommandError, "does not meet the password policy"):
                self.run_command()
