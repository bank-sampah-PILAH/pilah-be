from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class MultiplePrimariesMigrationTests(TransactionTestCase):
    def test_migration_preserves_existing_lead_and_allows_another(self) -> None:
        before = [("api", "0046_merge_geocoding_user_roles")]
        after = [("api", "0047_pengurusutamachangelog_and_more")]
        executor = MigrationExecutor(connection)
        executor.migrate(before)
        apps = executor.loader.project_state(before).apps
        bank = apps.get_model("api", "BankSampah").objects.create(
            nama="Bank Migrasi", alamat="Depok", kota="Depok", no_hp_pic="+628111111111"
        )
        old = apps.get_model("api", "User").objects.create(
            email="lead@example.test",
            nama="Lead",
            role="pengelola",
            roles=["pengelola"],
            bank_sampah=bank,
            is_primary_pengelola=True,
        )
        executor = MigrationExecutor(connection)
        executor.migrate(after)
        apps = executor.loader.project_state(after).apps
        User = apps.get_model("api", "User")
        self.assertTrue(User.objects.get(pk=old.pk).is_primary_pengelola)
        User.objects.create(
            email="second@example.test",
            nama="Second",
            role="pengelola",
            roles=["pengelola"],
            bank_sampah_id=bank.pk,
            is_primary_pengelola=True,
        )
        self.assertEqual(
            User.objects.filter(bank_sampah_id=bank.pk, is_primary_pengelola=True).count(), 2
        )
