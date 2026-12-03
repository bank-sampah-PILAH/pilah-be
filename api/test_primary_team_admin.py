from rest_framework.test import APITestCase

from api.models import User
from apps.bank_sampah.services import TeamService
from apps.bank_sampah.test_team_transfer import make_bank, make_pengurus


class TeamPrimaryAdminTests(APITestCase):
    def setUp(self) -> None:
        from django.contrib.admin.sites import AdminSite
        from django.test import RequestFactory

        from api.admin import UserAdmin

        self.bank = make_bank()
        self.owner = make_pengurus("owner-admin@example.test", self.bank, primary=True)
        self.member = make_pengurus("member-admin@example.test", self.bank)
        self.admin = UserAdmin(User, AdminSite())
        self.request = RequestFactory().post("/admin/api/user/")
        self.request.user = User.objects.create_superuser(
            email="admin@example.test", password="test-password", nama="Admin"
        )

    def test_lead_security_fields_are_read_only_and_bulk_delete_is_unavailable(self) -> None:
        self.assertTrue(
            {"is_primary_pengelola", "is_active", "bank_sampah", "is_profile_complete"}.issubset(
                set(self.admin.get_readonly_fields(self.request, self.owner))
            )
        )
        self.assertIn(
            "is_primary_pengelola", self.admin.get_readonly_fields(self.request, self.member)
        )
        self.assertNotIn("bank_sampah", self.admin.get_readonly_fields(self.request, self.member))
        self.assertFalse(self.admin.has_delete_permission(self.request, self.owner))
        self.assertNotIn("delete_selected", self.admin.get_actions(self.request))

    def test_stale_admin_form_cannot_move_or_deactivate_a_new_primary(self) -> None:
        from types import SimpleNamespace

        from django.core.exceptions import PermissionDenied

        stale = User.objects.get(pk=self.member.pk)
        TeamService.set_primary(self.owner, self.member.pk, primary=True)
        stale.bank_sampah = None
        stale.is_active = False
        stale.is_profile_complete = False
        with self.assertRaises(PermissionDenied):
            self.admin.save_model(
                self.request,
                stale,
                SimpleNamespace(changed_data=["bank_sampah", "is_active", "is_profile_complete"]),
                True,
            )
        self.member.refresh_from_db()
        self.assertTrue(self.member.is_primary_pengelola)
        self.assertTrue(self.member.is_active)
        self.assertTrue(self.member.is_profile_complete)
        self.assertEqual(self.member.bank_sampah_id, self.bank.pk)

    def test_unrelated_edit_preserves_concurrent_promotion(self) -> None:
        from types import SimpleNamespace

        stale = User.objects.get(pk=self.member.pk)
        TeamService.set_primary(self.owner, self.member.pk, primary=True)
        stale.nama = "Nama baru"
        self.admin.save_model(self.request, stale, SimpleNamespace(changed_data=["nama"]), True)
        self.member.refresh_from_db()
        self.assertEqual(self.member.nama, "Nama baru")
        self.assertTrue(self.member.is_primary_pengelola)

    def test_delete_rechecks_stale_primary(self) -> None:
        from django.core.exceptions import PermissionDenied

        stale = User.objects.get(pk=self.member.pk)
        TeamService.set_primary(self.owner, self.member.pk, primary=True)
        with self.assertRaises(PermissionDenied):
            self.admin.delete_model(self.request, stale)
        self.assertTrue(User.objects.filter(pk=self.member.pk).exists())

    def test_role_switch_keeps_pengurus_assignment(self) -> None:
        from types import SimpleNamespace

        owner = User.objects.get(pk=self.owner.pk)
        owner.role = User.Role.NASABAH
        owner.roles = [User.Role.NASABAH]
        self.admin.save_model(self.request, owner, SimpleNamespace(changed_data=["role"]), True)
        owner.refresh_from_db()
        self.assertEqual(owner.role, User.Role.NASABAH)
        self.assertIn(User.Role.PENGELOLA, owner.roles)
        self.assertTrue(owner.is_primary_pengelola)

    def test_inactive_or_incomplete_lead_can_be_repaired(self) -> None:
        from types import SimpleNamespace

        User.objects.filter(pk=self.owner.pk).update(is_active=False, is_profile_complete=False)
        owner = User.objects.get(pk=self.owner.pk)
        self.assertNotIn("is_active", self.admin.get_readonly_fields(self.request, owner))
        self.assertNotIn("is_profile_complete", self.admin.get_readonly_fields(self.request, owner))
        owner.is_active = True
        owner.is_profile_complete = True
        self.admin.save_model(
            self.request,
            owner,
            SimpleNamespace(changed_data=["is_active", "is_profile_complete"]),
            True,
        )
        owner.refresh_from_db()
        self.assertTrue(owner.is_active)
        self.assertTrue(owner.is_profile_complete)
        self.assertTrue(owner.is_primary_pengelola)

    def test_concurrent_bank_change_refuses_stale_admin_save(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch

        from django.core.exceptions import PermissionDenied

        stale = User.objects.get(pk=self.member.pk)
        other_bank = make_bank("Bank lain")
        User.objects.filter(pk=self.member.pk).update(bank_sampah=other_bank)
        # The first read sees the previous bank, as if the move committed
        # between that read and acquiring the row lock.
        with patch.object(User.objects, "get", return_value=stale):
            with self.assertRaisesMessage(PermissionDenied, "Data tim berubah"):
                self.admin.save_model(self.request, stale, SimpleNamespace(changed_data=[]), True)
        self.member.refresh_from_db()
        self.assertEqual(self.member.bank_sampah_id, other_bank.pk)

    def test_admin_cannot_make_an_eligible_lead_incomplete(self) -> None:
        from types import SimpleNamespace

        from django.core.exceptions import PermissionDenied

        self.owner.is_profile_complete = False
        with self.assertRaises(PermissionDenied):
            self.admin.save_model(
                self.request,
                self.owner,
                SimpleNamespace(changed_data=["is_profile_complete"]),
                True,
            )
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.is_profile_complete)

    def test_admin_cannot_deactivate_a_lead_but_can_deactivate_regular_staff(self) -> None:
        from types import SimpleNamespace

        from django.core.exceptions import PermissionDenied

        self.owner.is_active = False
        with self.assertRaisesMessage(PermissionDenied, "Kelola jabatan Pengurus Utama"):
            self.admin.save_model(
                self.request, self.owner, SimpleNamespace(changed_data=["is_active"]), True
            )
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.is_active)

        self.member.is_active = False
        self.admin.save_model(
            self.request, self.member, SimpleNamespace(changed_data=["is_active"]), True
        )
        self.member.refresh_from_db()
        self.assertFalse(self.member.is_active)

    def test_admin_preserves_role_integrity_for_legacy_inconsistent_lead(self) -> None:
        from types import SimpleNamespace

        from django.core.exceptions import PermissionDenied

        User.objects.filter(pk=self.owner.pk).update(
            roles=[User.Role.NASABAH], role=User.Role.NASABAH
        )
        owner = User.objects.get(pk=self.owner.pk)
        with self.assertRaises(PermissionDenied):
            self.admin.save_model(self.request, owner, SimpleNamespace(changed_data=[]), True)

    def test_admin_can_create_and_delete_an_ordinary_user(self) -> None:
        from types import SimpleNamespace

        user = User(email="ordinary@example.test", nama="Ordinary", role=User.Role.NASABAH)
        self.admin.save_model(self.request, user, SimpleNamespace(changed_data=[]), False)
        self.assertTrue(self.admin.has_delete_permission(self.request, user))
        self.admin.delete_model(self.request, user)
        self.assertFalse(User.objects.filter(pk=user.pk).exists())
