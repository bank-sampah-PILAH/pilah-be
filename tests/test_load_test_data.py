from decimal import Decimal
from unittest.mock import MagicMock, patch
from uuid import uuid4

from django.test import SimpleTestCase

from api.management.commands.load_test_data import Command
from api.models import Saldo


class LoadTestDataAuditTests(SimpleTestCase):
    def test_audit_balances_reports_every_incorrect_member(self) -> None:
        member_ids = [uuid4(), uuid4()]
        members = MagicMock()
        members.values_list.return_value = member_ids
        rows = MagicMock()
        rows.filter.return_value.values.return_value.annotate.return_value.values_list.return_value = [
            (member_ids[0], Decimal(10)),
            (member_ids[1], Decimal(20)),
        ]
        payout_rows = MagicMock()
        payout_rows.values.return_value.annotate.return_value.values_list.return_value = []
        balances = MagicMock()
        balances.values_list.return_value = [
            (member_ids[0], Decimal(0)),
            (member_ids[1], Decimal(0)),
        ]
        errors: list[str] = []

        with patch.object(Saldo.objects, "filter", return_value=balances):
            Command._audit_balances(errors, uuid4(), members, rows, payout_rows)

        self.assertEqual(
            errors,
            [f"Incorrect balance for {member_id}" for member_id in member_ids],
        )
