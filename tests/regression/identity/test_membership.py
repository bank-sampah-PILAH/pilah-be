"""Identity contracts: team roster and invite lifecycle."""

from datetime import timedelta

from django.core.cache import caches
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.bank_sampah.serializers import InviteAcceptSerializer
from apps.bank_sampah.views import PreviewInviteView
from tests.regression.helpers import RegressionTestCase


@override_settings(PILAH_WEB_ORIGIN="https://web.example.test")
class MembershipRegressionTests(RegressionTestCase):
    def test_team_list_contract(self) -> None:
        response = self.client.get("/api/v1/team")
        self.assertEqual(response.status_code, 200)
        self.assertIn("members", response.data)
        self.assertEqual(len(response.data["members"]), 1)

    def test_invite_get_is_read_only_and_returns_null_without_token(self) -> None:
        response = self.client.get("/api/v1/team/invite")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data,
            {"token": None, "invite_url": None, "expires_at": None},
        )
        self.bank.refresh_from_db()
        self.assertFalse(self.bank.invite_token)
        self.assertIsNone(self.bank.invite_token_expires)

    def test_invite_get_reads_current_link_without_rotating_or_extending(self) -> None:
        generated = self.client.post("/api/v1/team/invite", {}, format="json")
        expiry = generated.data["expires_at"]

        response = self.client.get("/api/v1/team/invite")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, generated.data)
        self.bank.refresh_from_db()
        self.assertEqual(self.bank.invite_token, generated.data["token"])
        self.assertEqual(self.bank.invite_token_expires, expiry)

    @override_settings(
        PILAH_PUBLIC_APP_URL="https://api.example.test",
        PILAH_WEB_ORIGIN="https://web.example.test/",
    )
    def test_team_invite_links_go_directly_to_web(self) -> None:
        generated = self.client.post("/api/v1/team/invite", {}, format="json")
        self.assertEqual(generated.status_code, 201)
        self.assertEqual(
            generated.data["invite_url"],
            f"https://web.example.test/#/invite/{generated.data['token']}",
        )
        self.bank.invite_token = "legacy+token?#/%"
        self.bank.save(update_fields=["invite_token"])
        current = self.client.get("/api/v1/team/invite")
        self.assertEqual(current.status_code, 200)
        self.assertEqual(
            current.data["invite_url"],
            "https://web.example.test/#/invite/legacy%2Btoken%3F%23%2F%25",
        )

    @override_settings(PILAH_WEB_ORIGIN="")
    def test_invite_generation_fails_without_web_origin_or_rotating_token(self) -> None:
        for method in (self.client.get, self.client.post):
            with self.subTest(method=method.__name__):
                self.assertEqual(method("/api/v1/team/invite").status_code, 503)
        self.bank.refresh_from_db()
        self.assertFalse(self.bank.invite_token)
        self.assertIsNone(self.bank.invite_token_expires)

        with self.settings(PILAH_WEB_ORIGIN="https://web.example.test"):
            generated = self.client.post("/api/v1/team/invite", {}, format="json")
        self.assertEqual(generated.status_code, 201)
        token, expiry = generated.data["token"], generated.data["expires_at"]

        self.assertEqual(
            self.client.post("/api/v1/team/invite", {}, format="json").status_code, 503
        )
        self.bank.refresh_from_db()
        self.assertEqual(self.bank.invite_token, token)
        self.assertEqual(self.bank.invite_token_expires, expiry)

    def test_invite_replacement_invalidates_previous_token(self) -> None:
        original = self.client.post("/api/v1/team/invite", {}, format="json")
        replacement = self.client.post("/api/v1/team/invite", {}, format="json")
        self.assertNotEqual(replacement.data["token"], original.data["token"])

        newcomer = self.fresh_pengelola("replaced@example.com")
        self.auth_as(newcomer)
        response = self.client.post(
            "/api/v1/invites/accept", {"token": original.data["token"]}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("tidak valid", response.data["error"].lower())

    def test_inactive_bank_cannot_create_invite_or_accept_invite(self) -> None:
        generated = self.client.post("/api/v1/team/invite", {}, format="json")
        self.bank.is_active = False
        self.bank.save(update_fields=["is_active"])

        self.assertEqual(
            self.client.post("/api/v1/team/invite", {}, format="json").status_code, 403
        )
        self.assertEqual(self.client.get("/api/v1/team/invite").status_code, 403)

        newcomer = self.fresh_pengelola("inactive@example.com")
        self.auth_as(newcomer)
        response = self.client.post(
            "/api/v1/invites/accept", {"token": generated.data["token"]}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("tidak aktif", response.data["error"].lower())

    def test_pending_bank_invite_cannot_be_accepted(self) -> None:
        generated = self.client.post("/api/v1/team/invite", {}, format="json")
        self.bank.status = "pending"
        self.bank.is_active = False
        self.bank.save(update_fields=["status", "is_active"])

        self.assertEqual(
            self.client.post("/api/v1/team/invite", {}, format="json").status_code, 403
        )
        self.assertEqual(self.client.get("/api/v1/team/invite").status_code, 403)

        newcomer = self.fresh_pengelola("pending-bank@example.com")
        self.auth_as(newcomer)
        response = self.client.post(
            "/api/v1/invites/accept", {"token": generated.data["token"]}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("tidak aktif", response.data["error"].lower())

    def test_invite_generate_accept_and_roster(self) -> None:
        generated = self.client.post("/api/v1/team/invite", {}, format="json")
        self.assertEqual(generated.status_code, 201)
        for key in ("token", "invite_url", "expires_at"):
            self.assertIn(key, generated.data)
        self.assertTrue(generated.data["invite_url"].endswith(f"/invite/{generated.data['token']}"))

        newcomer = self.fresh_pengelola("gabung@example.com")
        self.auth_as(newcomer)
        accepted = self.client.post(
            "/api/v1/invites/accept", {"token": generated.data["token"]}, format="json"
        )
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(accepted.data["outcome"], "join_success")

        # Joined but profile-incomplete: still gated out of active endpoints.
        self.assertEqual(self.client.get("/api/v1/team").status_code, 403)
        self.auth_as(self.user)
        members = self.client.get("/api/v1/team")
        self.assertEqual(len(members.data["members"]), 2)

    def test_anonymous_preview_only_reads_the_bank_name(self) -> None:
        generated = self.client.post("/api/v1/team/invite", {}, format="json")
        token = generated.data["token"]
        visitor = APIClient()
        for _ in range(2):
            response = visitor.post("/api/v1/invites/preview", {"token": token}, format="json")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"bank_sampah_nama": self.bank.nama})
            self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(self.client.get("/api/v1/team/invite").data, generated.data)
        self.assertEqual(len(self.client.get("/api/v1/team").data["members"]), 1)
        self.auth_as(self.fresh_pengelola("preview-then-join@example.com"))
        self.assertEqual(
            self.client.post("/api/v1/invites/accept", {"token": token}, format="json").status_code,
            200,
        )

    def test_anonymous_preview_uses_shared_throttle_and_returns_429(self) -> None:
        generated = self.client.post("/api/v1/team/invite", {}, format="json")
        visitor = APIClient()
        rate_limit_cache = caches["auth_rate_limit"]
        rate_limit_cache.clear()
        self.addCleanup(rate_limit_cache.clear)

        throttle = PreviewInviteView().get_throttles()[0]
        self.assertIs(getattr(throttle, "cache", None), rate_limit_cache)
        responses = [
            visitor.post(
                "/api/v1/invites/preview", {"token": generated.data["token"]}, format="json"
            )
            for _ in range(21)
        ]

        self.assertEqual([response.status_code for response in responses], [200] * 20 + [429])

    def test_invite_serializer_rejects_tokens_longer_than_the_model_field(self) -> None:
        for field in ("token", "invite_token"):
            with self.subTest(field=field):
                serializer = InviteAcceptSerializer(data={field: "x" * 121})
                self.assertFalse(serializer.is_valid())

    def test_preview_rejects_unusable_invites_without_disclosing_the_bank(self) -> None:
        invite = self.client.post("/api/v1/team/invite", {}, format="json").data
        current = self.client.post("/api/v1/team/invite", {}, format="json").data
        visitor = APIClient()
        for case, payload, changes in (
            ("missing", {}, {}),
            ("malformed", {"token": ["malformed"]}, {}),
            ("blank", {"token": " "}, {}),
            ("unknown", {"token": "unrecognized"}, {}),
            ("revoked", {"token": invite["token"]}, {}),
            ("expired", {"token": current["token"]}, {"invite_token_expires": timezone.now()}),
            ("inactive", {"token": current["token"]}, {"is_active": False}),
            ("pending", {"token": current["token"]}, {"status": "pending"}),
        ):
            with self.subTest(case=case):
                type(self.bank).objects.filter(pk=self.bank.pk).update(
                    **{
                        "invite_token_expires": current["expires_at"],
                        "is_active": True,
                        "status": "active",
                        **changes,
                    },
                )
                response = visitor.post("/api/v1/invites/preview", payload, format="json")
                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.json(), {"error": "Tautan undangan tidak valid atau sudah kedaluwarsa"}
                )
                self.assertIn("no-store", response["Cache-Control"])

    @override_settings(
        PILAH_WEB_ORIGIN="https://web.example.test",
        ALLOWED_HOSTS=["attacker.example.test"],
    )
    def test_invite_path_falls_back_to_configured_web_hash_path(self) -> None:
        response = self.client.get(
            "/invite/synthetic-token_123",
            HTTP_HOST="attacker.example.test",
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"],
            "https://web.example.test/#/invite/synthetic-token_123",
        )

    @override_settings(PILAH_WEB_ORIGIN="")
    def test_invite_redirect_is_unavailable_without_web_origin(self) -> None:
        for path in ("/invite", "/invite/synthetic-token_123"):
            with self.subTest(path=path):
                response = self.client.get(path)

                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.content, b"Tautan undangan sementara tidak tersedia.")
                self.assertEqual(response["Content-Type"], "text/plain; charset=utf-8")

    @override_settings(
        PILAH_WEB_ORIGIN="https://web.example.test",
        ALLOWED_HOSTS=["attacker.example.test"],
    )
    def test_legacy_invite_query_does_not_forward_token_to_browser(self) -> None:
        response = self.client.get(
            "/invite?token=synthetic-token",
            HTTP_HOST="attacker.example.test",
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "https://web.example.test/#/invite")

    def test_invite_accept_rejects_expired(self) -> None:
        generated = self.client.post("/api/v1/team/invite", {}, format="json")
        self.bank.invite_token_expires = timezone.now() - timedelta(days=1)
        self.bank.save(update_fields=["invite_token_expires"])
        newcomer = self.fresh_pengelola("telat@example.com")
        self.auth_as(newcomer)
        response = self.client.post(
            "/api/v1/invites/accept", {"token": generated.data["token"]}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("kedaluwarsa", response.data["error"].lower())

    def test_invite_accept_rejects_bogus_token(self) -> None:
        for path in ("/api/v1/invites/accept", "/api/v1/bank-sampah/invite/join"):
            with self.subTest(path=path):
                response = self.client.post(path, {"token": "bogus-token"}, format="json")
                self.assertGreaterEqual(response.status_code, 400)

    def test_invite_accept_rejects_missing_token(self) -> None:
        response = self.client.post("/api/v1/invites/accept", {}, format="json")
        self.assertGreaterEqual(response.status_code, 400)

    def test_invite_access_is_limited_to_primary_pengelola(self) -> None:
        other_bank = type(self.bank).objects.create(
            nama="Bank Lain", alamat="Depok", kota="Depok", no_hp_pic="+628123456788"
        )
        users = (
            self.make_user("anggota@example.com", "pengelola", self.bank),
            self.make_user("nasabah@example.com", "nasabah", self.bank),
            self.make_user("tanpa-bank@example.com", "pengelola"),
        )
        cross_bank_primary = self.make_user(
            "pengurus-utama-lain@example.com", "pengelola", other_bank
        )
        cross_bank_primary.is_primary_pengelola = True
        cross_bank_primary.save(update_fields=["is_primary_pengelola"])
        for user in users:
            self.auth_as(user)
            for method in (self.client.get, self.client.post):
                with self.subTest(user=user.email, method=method.__name__):
                    response = (
                        method("/api/v1/team/invite", {})
                        if method == self.client.post
                        else method("/api/v1/team/invite")
                    )
                    self.assertEqual(response.status_code, 403)
                    self.assertTrue(response.data["error"])
        # The route has no bank identifier: an authenticated primary manager
        # acts only on their own bank, not on the caller's bank.
        self.auth_as(cross_bank_primary)
        self.assertEqual(self.client.get("/api/v1/team/invite").status_code, 200)
        self.assertEqual(self.client.post("/api/v1/team/invite", {}).status_code, 201)
