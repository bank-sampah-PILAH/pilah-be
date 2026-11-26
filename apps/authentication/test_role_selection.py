from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from api.models import User
from apps.authentication.services import AuthService


class RoleSelectionTest(TestCase):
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
        response = self.client.post(
            "/api/v1/auth/select-role", {"role": "nasabah"}, format="json"
        )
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
        for body in ({}, {"role": ""}, {"role": None}, {"role": "unknown"}, {"role": []}):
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
