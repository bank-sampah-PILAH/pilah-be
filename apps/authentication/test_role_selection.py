from typing import Any
from unittest.mock import patch

from django.test import override_settings
from rest_framework.test import APIClient, APITestCase
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from api.models import BankSampah, Nasabah, User
from apps.authentication.services import AuthService, AuthServiceError, OnboardingService


class RoleSelectionTest(APITestCase):
    def setUp(self) -> None:
        self.user = User.objects.create_user(
            email="multi-role@example.test",
            password="test-password",
            email_verified=True,
            role=User.Role.PENGELOLA,
            roles=[User.Role.PENGELOLA, User.Role.NASABAH],
            is_profile_complete=True,
        )
        self.client = APIClient()
        self.original = AuthService._session_response(self.user, is_new_user=False)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.original['access_token']}")

    def test_login_returns_assigned_roles_without_changing_primary_role(self) -> None:
        response = self.client.post(
            "/api/v1/auth/login",
            {"email": self.user.email, "password": "test-password"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["user"].get("roles"), ["pengelola", "nasabah"])
        self.assertEqual(response.data["user"]["role"], "pengelola")

    def test_session_restore_returns_assigned_roles(self) -> None:
        response = self.client.get("/api/v1/auth/me")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data.get("roles"), ["pengelola", "nasabah"])
        self.assertEqual(response.data["role"], "pengelola")

    def test_selecting_nasabah_issues_role_scoped_tokens_without_mutating_account(self) -> None:
        response = self.client.post("/api/v1/auth/select-role", {"role": "nasabah"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["user"]["role"], "nasabah")
        self.assertEqual(response.data["user"]["roles"], ["pengelola", "nasabah"])
        self.assertEqual(response.data["next_step"], "register_nasabah")
        self.assertEqual(AccessToken(response.data["access_token"])["role"], "nasabah")
        self.assertEqual(RefreshToken(response.data["refresh_token"])["role"], "nasabah")
        self.user.refresh_from_db()
        self.assertEqual(self.user.role, "pengelola")
        self.assertEqual(self.user.roles, ["pengelola", "nasabah"])
        self.assertFalse(self.user.role_change_logs.exists())

    def test_selection_requires_a_valid_role_field(self) -> None:
        payloads: list[dict[str, Any]] = [
            {},
            {"role": ""},
            {"role": None},
            {"role": "unknown"},
            {"role": []},
        ]
        for body in payloads:
            with self.subTest(body=body):
                response = self.client.post("/api/v1/auth/select-role", body, format="json")
                self.assertEqual(response.status_code, 422)
                self.assertIn("role", response.data["errors"])
                self.assertNotIn("access_token", response.data)

    def test_selecting_an_unassigned_role_is_rejected(self) -> None:
        response = self.client.post(
            "/api/v1/auth/select-role", {"role": "superadmin"}, format="json"
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data["code"], "role_not_assigned")
        self.assertNotIn("access_token", response.data)
        self.user.refresh_from_db()
        self.assertEqual(self.user.role, "pengelola")
        self.assertEqual(self.user.roles, ["pengelola", "nasabah"])

    @override_settings(PILAH_SUPERADMIN_EMAILS=[], PILAH_REVIEW_SUPERADMIN_EMAILS=[])
    def test_assigned_superadmin_still_requires_the_allowlist(self) -> None:
        self.user.roles = ["pengelola", "nasabah", "superadmin"]
        self.user.save(update_fields=["roles"])
        response = self.client.post(
            "/api/v1/auth/select-role", {"role": "superadmin"}, format="json"
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data["code"], "superadmin_not_allowlisted")
        self.assertNotIn("access_token", response.data)

    def test_each_selected_role_reaches_its_home_and_keeps_other_sessions_independent(self) -> None:
        bank = BankSampah.objects.create(
            nama="Bank Demo", no_hp_pic="+628123456789", status=BankSampah.Status.ACTIVE
        )
        self.user.bank_sampah = bank
        self.user.save(update_fields=["bank_sampah"])
        Nasabah.objects.create(
            user=self.user,
            bank_sampah=bank,
            nomor="NAS-001",
            nama="Demo",
            alamat="Jl. Demo",
            no_hp="+628123456789",
            email=self.user.email,
        )
        nasabah = self.client.post("/api/v1/auth/select-role", {"role": "nasabah"}, format="json")
        self.assertEqual(nasabah.status_code, 200)
        self.assertEqual(nasabah.data["next_step"], "nasabah_dashboard")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {nasabah.data['access_token']}")
        restored = self.client.get("/api/v1/auth/me")
        self.assertEqual(restored.data["role"], "nasabah")
        self.assertEqual(restored.data["state"], "nasabah_dashboard")
        refreshed = self.client.post(
            "/api/v1/auth/refresh", {"refresh_token": nasabah.data["refresh_token"]}, format="json"
        )
        self.assertEqual(refreshed.status_code, 200)
        self.assertEqual(AccessToken(refreshed.data["access_token"])["role"], "nasabah")
        pengurus = self.client.post(
            "/api/v1/auth/select-role", {"role": "pengelola"}, format="json"
        )
        self.assertEqual(pengurus.status_code, 200)
        self.assertEqual(pengurus.data["user"]["role"], "pengelola")
        self.assertEqual(pengurus.data["next_step"], "dashboard")
        self.assertEqual(RefreshToken(pengurus.data["refresh_token"])["role"], "pengelola")
        # Selecting on one device never changes another device's bearer.
        self.assertEqual(self.client.get("/api/v1/auth/me").data["role"], "nasabah")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.original['access_token']}")
        self.assertEqual(self.client.get("/api/v1/auth/me").data["role"], "pengelola")
        self.user.refresh_from_db()
        self.assertEqual(self.user.role, "pengelola")
        self.assertEqual(self.user.roles, ["pengelola", "nasabah"])

    def test_selection_requires_authentication(self) -> None:
        self.client.credentials()
        response = self.client.post("/api/v1/auth/select-role", {"role": "nasabah"}, format="json")
        self.assertEqual(response.status_code, 401)
        self.assertNotIn("access_token", response.data)

    def test_account_deactivated_before_the_activation_lock_cannot_get_new_tokens(self) -> None:
        User.objects.filter(pk=self.user.pk).update(is_active=False)
        # The instance passed by authentication may have been read before deactivation.
        with self.assertRaises(AuthServiceError) as rejected:
            AuthService.select_role(self.user, "nasabah")
        self.assertEqual(rejected.exception.code, "account_inactive")
        self.assertEqual(rejected.exception.status_code, 401)

    def test_bearer_role_revoked_after_authentication_is_rechecked_under_lock(self) -> None:
        token = AccessToken.for_user(self.user)
        token["role"] = "nasabah"
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        lock_account = OnboardingService.lock_account

        def revoke_before_lock(user: User) -> None:
            User.objects.filter(pk=user.pk).update(roles=["pengelola"])
            lock_account(user)

        with patch.object(OnboardingService, "lock_account", side_effect=revoke_before_lock):
            response = self.client.post(
                "/api/v1/auth/select-role", {"role": "pengelola"}, format="json"
            )
        self.assertEqual(response.status_code, 401)
        self.assertNotIn("access_token", response.data)

    def test_revoked_target_is_rejected_and_its_old_token_cannot_select_again(self) -> None:
        selected = self.client.post("/api/v1/auth/select-role", {"role": "nasabah"}, format="json")
        self.assertEqual(selected.status_code, 200)
        User.objects.filter(pk=self.user.pk).update(roles=["pengelola"])
        # The service must reload under its account lock, even for a stale caller.
        with self.assertRaises(AuthServiceError) as rejected:
            AuthService.select_role(self.user, "nasabah")
        self.assertEqual(rejected.exception.code, "role_not_assigned")
        response = self.client.post("/api/v1/auth/select-role", {"role": "nasabah"}, format="json")
        self.assertEqual(response.status_code, 403)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {selected.data['access_token']}")
        response = self.client.post(
            "/api/v1/auth/select-role", {"role": "pengelola"}, format="json"
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            self.client.post(
                "/api/v1/auth/refresh",
                {"refresh_token": selected.data["refresh_token"]},
                format="json",
            ).status_code,
            401,
        )

    def test_single_role_login_keeps_its_existing_session_behavior(self) -> None:
        self.user.roles = ["pengelola"]
        self.user.save(update_fields=["roles"])
        response = self.client.post(
            "/api/v1/auth/login",
            {"email": self.user.email, "password": "test-password"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["user"]["roles"], ["pengelola"])
        self.assertEqual(response.data["next_step"], "register_bank_sampah")
        self.assertEqual(AccessToken(response.data["access_token"])["role"], "pengelola")

    @override_settings(PILAH_SUPERADMIN_EMAILS=["multi-role@example.test"])
    def test_allowlisted_assigned_superadmin_can_select_its_home(self) -> None:
        self.user.roles = ["pengelola", "superadmin"]
        self.user.save(update_fields=["roles"])
        response = self.client.post(
            "/api/v1/auth/select-role", {"role": "superadmin"}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["next_step"], "superadmin_dashboard")
        self.assertEqual(AccessToken(response.data["access_token"])["role"], "superadmin")
