"""Reset every synthetic @example.test account to the shared UAT password.

The Sprint 4 fixture creates 76 accounts with addresses in the reserved
``example.test`` domain. ``seed_uat_sprint4`` only creates them, so this command
updates the password of accounts that already exist without touching any other
row.
"""

from argparse import ArgumentParser
from typing import Any

from django.contrib.auth.hashers import make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from api.management.commands.seed_uat_sprint4 import UAT_PASSWORD
from api.models import User

UAT_EMAIL_SUFFIX = "@example.test"


class Command(BaseCommand):
    help = "Set the shared UAT password on every @example.test account."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report the affected accounts without saving.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            validate_password(UAT_PASSWORD)
        except ValidationError as exc:
            raise CommandError("UAT password does not meet the password policy.") from exc
        accounts = User.objects.filter(email__iendswith=UAT_EMAIL_SUFFIX).only("pk", "password")
        affected = [user.pk for user in accounts if not user.check_password(UAT_PASSWORD)]
        if options["dry_run"]:
            self.stdout.write(
                f"Would update {len(affected)} of {accounts.count()} @example.test accounts."
            )
            return
        if not affected:
            self.stdout.write("No @example.test account needs the shared UAT password.")
            return
        with transaction.atomic():
            User.objects.filter(pk__in=affected).update(
                password=make_password(UAT_PASSWORD),
                updated_at=timezone.now(),
            )
        self.stdout.write(self.style.SUCCESS(f"Updated {len(affected)} @example.test accounts."))
