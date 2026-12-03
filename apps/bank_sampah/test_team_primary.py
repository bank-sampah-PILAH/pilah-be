import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any
from unittest import mock

from django.db import close_old_connections, connection
from django.test import TransactionTestCase, skipUnlessDBFeature
from rest_framework.test import APIClient, APITestCase

from api.models import PengurusUtamaChangeLog, PushNotification, User
from apps.bank_sampah.serializers import BankSampahApprovalListSerializer
from apps.bank_sampah.services import TeamService
from apps.bank_sampah.test_team_transfer import make_bank, make_pengurus

PROMOTE = "/api/v1/team/promote"
DEMOTE = "/api/v1/team/demote"


class TeamPrimaryTests(APITestCase):
    def setUp(self) -> None:
        self.bank = make_bank()
        self.owner = make_pengurus("owner@example.test", self.bank, primary=True)
        self.other = make_pengurus("other@example.test", self.bank)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def post(self, url: str, member: User) -> Any:
        return self.client.post(url, {"id": str(member.pk)}, format="json")

    def test_promote_then_demote_preserves_the_caller_and_audits(self) -> None:
        response = self.client.post(PROMOTE, {"id": str(self.other.pk)}, format="json")
        self.assertEqual(response.status_code, 200)
        members = {m["id"]: m for m in response.json()["members"]}
        self.assertTrue(members[str(self.owner.pk)]["is_primary_pengelola"])
        self.assertTrue(members[str(self.other.pk)]["is_primary_pengelola"])
        response = self.client.post(DEMOTE, {"id": str(self.other.pk)}, format="json")
        self.assertEqual(response.status_code, 200)
        self.other.refresh_from_db()
        self.assertFalse(self.other.is_primary_pengelola)
        self.assertEqual(
            set(PengurusUtamaChangeLog.objects.values_list("action", flat=True)),
            {"promoted", "demoted"},
        )
        for log in PengurusUtamaChangeLog.objects.all():
            self.assertEqual(
                (log.actor_id, log.target_id, log.bank_sampah_id),
                (self.owner.pk, self.other.pk, self.bank.pk),
            )

    def test_superadmin_payload_includes_all_active_primary_managers(self) -> None:
        TeamService.set_primary(self.owner, self.other.pk, primary=True)
        inactive = make_pengurus(
            "inactive-lead@example.test", self.bank, primary=True, is_active=False
        )
        data = BankSampahApprovalListSerializer(self.bank).data
        self.assertEqual(
            {member["id"] for member in data["pengelola_utama_list"]},
            {str(self.owner.pk), str(self.other.pk)},
        )
        self.assertNotIn(str(inactive.pk), [m["id"] for m in data["pengelola_utama_list"]])
        self.assertIn(data["pengelola_utama"]["id"], {str(self.owner.pk), str(self.other.pk)})

    def test_role_changes_notify_and_demote_revokes_invite(self) -> None:
        token = TeamService.generate_invite(self.bank)
        self.assertTrue(token)
        self.assertEqual(self.post(PROMOTE, self.other).status_code, 200)
        self.assertEqual(self.post(DEMOTE, self.other).status_code, 200)
        self.bank.refresh_from_db()
        self.assertEqual(self.bank.invite_token, "")
        self.assertIsNone(self.bank.invite_token_expires)
        self.assertCountEqual(
            list(PushNotification.objects.filter(user=self.other).values_list("title", flat=True)),
            ["Anda kini Pengurus Utama", "Jabatan Pengurus Utama berakhir"],
        )

    def test_actionable_errors_for_incomplete_and_stale_roles(self) -> None:
        self.other.is_profile_complete = False
        self.other.save(update_fields=["is_profile_complete"])
        response = self.post(PROMOTE, self.other)
        self.assertEqual(response.json()["error"], "Pengurus ini belum melengkapi profil.")
        self.other.is_profile_complete = True
        self.other.save(update_fields=["is_profile_complete"])
        response = self.post(DEMOTE, self.other)
        self.assertEqual(
            response.json()["error"], "Jabatan pengurus sudah berubah, muat ulang daftar tim."
        )
        self.client.force_authenticate(self.other)
        response = self.post(PROMOTE, self.owner)
        self.assertIn("mengelola tim", str(response.data))

    def test_handover_to_existing_primary_does_not_repeat_notification(self) -> None:
        self.other.is_primary_pengelola = True
        self.other.save(update_fields=["is_primary_pengelola"])
        TeamService.generate_invite(self.bank)
        TeamService.transfer_primary(self.owner, self.other.pk)
        self.bank.refresh_from_db()
        self.assertEqual(self.bank.invite_token, "")
        self.assertFalse(PushNotification.objects.filter(user=self.other).exists())

    def test_only_primary_can_change_roles(self) -> None:
        self.client.force_authenticate(self.other)
        for url in (PROMOTE, DEMOTE):
            response = self.client.post(url, {"id": str(self.owner.pk)}, format="json")
            self.assertEqual(response.status_code, 403)
        self.assertFalse(PengurusUtamaChangeLog.objects.exists())

    def test_self_unknown_cross_bank_and_inactive_targets_rejected(self) -> None:
        outsider = make_pengurus("outsider@example.test", make_bank("Mawar"))
        inactive = make_pengurus("inactive@example.test", self.bank, is_active=False)
        incomplete = make_pengurus("incomplete@example.test", self.bank, is_profile_complete=False)
        for url in (PROMOTE, DEMOTE):
            for target, status in (
                (self.owner.pk, 400),
                (outsider.pk, 404),
                (inactive.pk, 404),
                (incomplete.pk, 404 if url == PROMOTE else 400),
                (uuid.uuid4(), 404),
            ):
                with self.subTest(url=url, target=target):
                    response = self.client.post(url, {"id": str(target)}, format="json")
                    self.assertEqual(response.status_code, status)
        self.assertFalse(PengurusUtamaChangeLog.objects.exists())

    def test_incomplete_lead_can_be_demoted_by_an_eligible_lead(self) -> None:
        self.other.is_primary_pengelola = True
        self.other.is_profile_complete = False
        self.other.save(update_fields=["is_primary_pengelola", "is_profile_complete"])
        response = self.client.post(DEMOTE, {"id": str(self.other.pk)}, format="json")
        self.assertEqual(response.status_code, 200)
        self.other.refresh_from_db()
        self.assertFalse(self.other.is_primary_pengelola)

    def test_repeated_promote_or_demote_is_rejected_without_extra_audit(self) -> None:
        self.assertEqual(self.client.post(DEMOTE, {"id": str(self.other.pk)}).status_code, 400)
        self.assertEqual(self.client.post(PROMOTE, {"id": str(self.other.pk)}).status_code, 200)
        self.assertEqual(self.client.post(PROMOTE, {"id": str(self.other.pk)}).status_code, 400)
        self.assertEqual(PengurusUtamaChangeLog.objects.count(), 1)

    def test_malformed_request_and_anonymous_caller(self) -> None:
        for url in (PROMOTE, DEMOTE):
            self.assertEqual(self.client.post(url, {"id": "invalid"}).status_code, 422)
            self.assertEqual(APIClient().post(url, {"id": str(self.other.pk)}).status_code, 401)

    def test_audit_failure_rolls_back_change(self) -> None:
        with mock.patch.object(TeamService, "_audit", side_effect=RuntimeError("audit failed")):
            with self.assertRaises(RuntimeError):
                TeamService.set_primary(self.owner, self.other.pk, primary=True)
        self.other.refresh_from_db()
        self.assertFalse(self.other.is_primary_pengelola)

    def test_stale_or_inactive_caller_cannot_change_roles(self) -> None:
        stale = User.objects.get(pk=self.owner.pk)
        User.objects.filter(pk=self.owner.pk).update(is_primary_pengelola=False)
        with self.assertRaises(PermissionError):
            TeamService.set_primary(stale, self.other.pk, primary=True)
        User.objects.filter(pk=self.owner.pk).update(is_primary_pengelola=True, is_active=False)
        with self.assertRaises(PermissionError):
            TeamService.set_primary(stale, self.other.pk, primary=True)
        User.objects.filter(pk=self.owner.pk).update(is_active=True, is_profile_complete=False)
        with self.assertRaises(PermissionError):
            TeamService.set_primary(stale, self.other.pk, primary=True)

    def test_legacy_transfer_refuses_incomplete_target(self) -> None:
        self.other.is_profile_complete = False
        self.other.save(update_fields=["is_profile_complete"])
        response = self.client.post("/api/v1/team/transfer", {"id": str(self.other.pk)})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"], "Pengurus ini belum melengkapi profil.")
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.is_primary_pengelola)

    def test_removing_another_primary_preserves_actor_and_audits_removal(self) -> None:
        TeamService.set_primary(self.owner, self.other.pk, primary=True)
        self.assertEqual(self.client.delete(f"/api/v1/team/{self.other.pk}").status_code, 204)
        self.owner.refresh_from_db()
        self.other.refresh_from_db()
        self.assertTrue(self.owner.is_primary_pengelola)
        self.assertIsNone(self.other.bank_sampah_id)
        self.assertTrue(
            PushNotification.objects.filter(
                user=self.other, title="Keanggotaan pengurus berakhir"
            ).exists()
        )
        self.assertTrue(
            PengurusUtamaChangeLog.objects.filter(
                actor=self.owner, target=self.other, bank_sampah=self.bank, action="removed"
            ).exists()
        )

    def test_legacy_transfer_to_existing_primary_retains_a_primary(self) -> None:
        TeamService.set_primary(self.owner, self.other.pk, primary=True)
        response = self.client.post("/api/v1/team/transfer", {"id": str(self.other.pk)})
        self.assertEqual(response.status_code, 200)
        self.owner.refresh_from_db()
        self.other.refresh_from_db()
        self.assertFalse(self.owner.is_primary_pengelola)
        self.assertTrue(self.other.is_primary_pengelola)
        self.assertEqual(PengurusUtamaChangeLog.objects.filter(action="promoted").count(), 1)
        self.assertTrue(
            PengurusUtamaChangeLog.objects.filter(
                actor=self.owner, target=self.owner, action="demoted"
            ).exists()
        )

    def test_view_handles_lost_permission_race(self) -> None:
        with mock.patch.object(
            TeamService, "set_primary", side_effect=PermissionError("Akses ditolak")
        ):
            response = self.client.post(PROMOTE, {"id": str(self.other.pk)})
        self.assertEqual(response.status_code, 403)

    def test_api_errors_do_not_expose_internal_exception_details(self) -> None:
        for exception, status, message in (
            (
                PermissionError("private permission details"),
                403,
                "Hak Pengurus Utama Anda sudah berubah, muat ulang halaman.",
            ),
            (ValueError("private validation details"), 400, "Permintaan tidak valid."),
            (LookupError("private lookup details"), 404, "Data tidak ditemukan."),
        ):
            with self.subTest(error=type(exception).__name__):
                with mock.patch.object(TeamService, "set_primary", side_effect=exception):
                    response = self.client.post(PROMOTE, {"id": str(self.other.pk)})
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json(), {"error": message})


@skipUnlessDBFeature("has_select_for_update")
class TeamPrimaryConcurrencyTests(TransactionTestCase):
    def test_two_primaries_cannot_demote_each_other_concurrently(self) -> None:
        bank = make_bank()
        first = make_pengurus("first@example.test", bank, primary=True)
        second = make_pengurus("second@example.test", bank, primary=True)
        barrier = Barrier(2)

        def demote(actor_id: uuid.UUID, target_id: uuid.UUID) -> str:
            close_old_connections()
            try:
                actor = User.objects.get(pk=actor_id)
                barrier.wait(timeout=10)
                try:
                    TeamService.set_primary(actor, target_id, primary=False)
                    return "ok"
                except PermissionError:
                    return "forbidden"
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(demote, first.pk, second.pk),
                executor.submit(demote, second.pk, first.pk),
            ]
            outcomes = [f.result(timeout=20) for f in futures]
        self.assertCountEqual(outcomes, ["ok", "forbidden"])
        self.assertEqual(
            User.objects.filter(
                bank_sampah=bank, is_primary_pengelola=True, is_active=True
            ).count(),
            1,
        )
        self.assertEqual(PengurusUtamaChangeLog.objects.filter(action="demoted").count(), 1)
