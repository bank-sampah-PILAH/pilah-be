from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from api.management.commands.seed_staging_dual_role_account import (
    CONFIRMATION,
    DUAL_ROLE_BANK_ID,
    DUAL_ROLE_BANK_NAME,
    DUAL_ROLE_EMAIL,
    DUAL_ROLE_MEMBERSHIP_ID,
    DUAL_ROLE_NAME,
    DUAL_ROLE_USER_ID,
    TWO_BANK_EMAIL,
    TWO_BANK_MANAGED_BANK_ID,
    TWO_BANK_MANAGED_BANK_NAME,
    TWO_BANK_USER_ID,
)
from api.management.commands.seed_staging_review_account import (
    REVIEW_OWN_BANK_ID,
    REVIEW_OWN_BANK_NAME,
)
from api.models import BankSampah, Nasabah, User
from apps.authentication.services import AuthService, AuthServiceError

FIXTURE_PASSWORD = "DualRoleLogin-Test-74!"
FIXTURE_EMAILS = (DUAL_ROLE_EMAIL, TWO_BANK_EMAIL)


@override_settings(
    DEBUG=False,
    PILAH_ENVIRONMENT="staging",
    PILAH_REVIEW_ACCOUNT_PASSWORD=FIXTURE_PASSWORD,
)
class SeedStagingDualRoleAccountTests(TestCase):
    def setUp(self) -> None:
        self.review_bank = BankSampah.objects.create(
            id=REVIEW_OWN_BANK_ID,
            nama=REVIEW_OWN_BANK_NAME,
            no_hp_pic="",
            jenis_organisasi=BankSampah.OrganizationType.MANDIRI,
            status=BankSampah.Status.ACTIVE,
            is_active=True,
        )

    @staticmethod
    def _seed() -> None:
        call_command("seed_staging_dual_role_account", f"--confirm={CONFIRMATION}")

    def test_the_dual_role_account_manages_one_bank_and_saves_at_another(self) -> None:
        self._seed()

        user = User.objects.get(email=DUAL_ROLE_EMAIL)
        self.assertEqual(user.role, User.Role.PENGELOLA)
        self.assertEqual(sorted(user.roles), ["nasabah", "pengelola"])
        self.assertEqual(user.bank_sampah_id, DUAL_ROLE_BANK_ID)
        self.assertTrue(user.is_primary_pengelola)
        self.assertTrue(user.check_password(FIXTURE_PASSWORD))

        membership = Nasabah.objects.get(pk=DUAL_ROLE_MEMBERSHIP_ID)
        self.assertEqual(membership.user_id, user.pk)
        self.assertEqual(membership.bank_sampah_id, REVIEW_OWN_BANK_ID)
        self.assertEqual(membership.status, Nasabah.Status.APPROVED)
        self.assertTrue(membership.is_active)
        # The point of the fixture: the bank it manages and the bank it saves at
        # are two different organisations.
        self.assertNotEqual(membership.bank_sampah_id, user.bank_sampah_id)

    def test_each_active_role_resolves_its_own_organisation(self) -> None:
        self._seed()
        user = User.objects.get(email=DUAL_ROLE_EMAIL)

        as_pengelola = AuthService.session_bank_data(user, active_role=User.Role.PENGELOLA)
        as_nasabah = AuthService.session_bank_data(user, active_role=User.Role.NASABAH)

        self.assertEqual(as_pengelola["bank_sampah_id"], str(DUAL_ROLE_BANK_ID))
        self.assertEqual(as_pengelola["bank_sampah_nama"], DUAL_ROLE_BANK_NAME)
        self.assertEqual(as_nasabah["bank_sampah_id"], str(REVIEW_OWN_BANK_ID))
        self.assertEqual(as_nasabah["bank_sampah_nama"], REVIEW_OWN_BANK_NAME)

    def test_the_two_bank_nasabah_gets_no_bank_context_at_all(self) -> None:
        """The fixture exists to make this null visible on a real screen.

        ``session_bank_data`` refuses to choose between two memberships, so
        every bank field comes back null. The navigation shell has no bank name
        to draw for this account.

        The account manages a bank of its own on purpose. Without one, this null
        would also be what an implementation that silently inherited the managed
        bank produced, because there would be nothing to inherit. Here a leak
        would show up as a bank name.
        """
        self._seed()
        user = User.objects.get(email=TWO_BANK_EMAIL)

        self.assertEqual(user.bank_sampah_id, TWO_BANK_MANAGED_BANK_ID)
        self.assertEqual(sorted(user.roles), ["nasabah", "pengelola"])
        self.assertEqual(
            set(Nasabah.objects.filter(user=user).values_list("bank_sampah_id", flat=True)),
            {REVIEW_OWN_BANK_ID, DUAL_ROLE_BANK_ID},
        )

        session = AuthService.session_bank_data(user, active_role=User.Role.NASABAH)
        self.assertEqual(
            session,
            {"bank_sampah_id": None, "bank_sampah_nama": None, "bank_sampah_status": None},
        )
        # In pengelola mode the same account does name its own bank, so the null
        # above is about membership ambiguity and not a missing bank.
        self.assertEqual(
            AuthService.session_bank_data(user, active_role=User.Role.PENGELOLA)[
                "bank_sampah_nama"
            ],
            TWO_BANK_MANAGED_BANK_NAME,
        )

    def test_seeding_twice_changes_nothing(self) -> None:
        self._seed()
        before = {
            "users": set(User.objects.values_list("pk", flat=True)),
            "banks": set(BankSampah.objects.values_list("pk", flat=True)),
            "memberships": set(Nasabah.objects.values_list("pk", flat=True)),
        }

        self._seed()

        self.assertEqual(set(User.objects.values_list("pk", flat=True)), before["users"])
        self.assertEqual(set(BankSampah.objects.values_list("pk", flat=True)), before["banks"])
        self.assertEqual(set(Nasabah.objects.values_list("pk", flat=True)), before["memberships"])
        self.assertEqual(Nasabah.objects.filter(user__email=TWO_BANK_EMAIL).count(), 2)

    def test_both_fixtures_can_actually_log_in(self) -> None:
        """The whole point: a QA account nobody can sign in to is useless.

        Verification is satisfied on the row rather than by an entry in
        ``PILAH_EMAIL_VERIFICATION_EXEMPT_EMAILS``, so these log in with no
        environment configured. The override below proves exactly that: the
        allowlist is empty and login still succeeds.
        """
        self._seed()

        with override_settings(PILAH_EMAIL_VERIFICATION_EXEMPT_EMAILS=()):
            for email, expected_role in (
                (DUAL_ROLE_EMAIL, User.Role.PENGELOLA),
                (TWO_BANK_EMAIL, User.Role.NASABAH),
            ):
                with self.subTest(email=email):
                    session = AuthService.login_with_password(email, FIXTURE_PASSWORD)
                    self.assertEqual(session["user"]["role"], expected_role)
                    self.assertEqual(sorted(session["user"]["roles"]), ["nasabah", "pengelola"])
                    self.assertTrue(session["access_token"])
                    self.assertTrue(session["refresh_token"])

    def test_a_half_built_fixture_row_is_repaired_into_shape(self) -> None:
        """An earlier run, or a hand edit on staging, must not leave it stuck.

        The repair path is the one that runs on every seed after the first, and
        a row that is almost right is the interesting case: single role,
        unverified, no phone. Seeding again has to finish the job rather than
        skip it because the email already exists.

        The row carries the reserved primary key, because that is what an
        earlier run of this command leaves behind and it is the only thing that
        makes the row repairable at all.
        """
        User.objects.create_user(
            id=DUAL_ROLE_USER_ID,
            email=DUAL_ROLE_EMAIL,
            nama="",
            role=User.Role.PENGELOLA,
            roles=[User.Role.PENGELOLA],
            password="SomethingElse-74!",
        )

        self._seed()

        user = User.objects.get(email=DUAL_ROLE_EMAIL)
        self.assertEqual(sorted(user.roles), ["nasabah", "pengelola"])
        self.assertEqual(user.bank_sampah_id, DUAL_ROLE_BANK_ID)
        self.assertTrue(user.email_verified)
        self.assertTrue(user.is_profile_complete)
        self.assertTrue(user.is_primary_pengelola)
        self.assertEqual(user.nama, DUAL_ROLE_NAME)
        self.assertTrue(user.no_hp)
        # Repaired all the way to a working login, including the password.
        with override_settings(PILAH_EMAIL_VERIFICATION_EXEMPT_EMAILS=()):
            session = AuthService.login_with_password(DUAL_ROLE_EMAIL, FIXTURE_PASSWORD)
        self.assertEqual(session["user"]["role"], User.Role.PENGELOLA)

    def test_a_filled_in_field_is_left_alone(self) -> None:
        """Only blanks are filled. A name somebody set on staging survives."""
        User.objects.create_user(
            id=TWO_BANK_USER_ID,
            email=TWO_BANK_EMAIL,
            nama="Nama Yang Sudah Diisi",
            role=User.Role.NASABAH,
            roles=[User.Role.NASABAH],
            password=FIXTURE_PASSWORD,
        )

        self._seed()

        self.assertEqual(User.objects.get(email=TWO_BANK_EMAIL).nama, "Nama Yang Sudah Diisi")

    def test_a_wrong_password_is_still_refused(self) -> None:
        self._seed()

        with self.assertRaises(AuthServiceError):
            AuthService.login_with_password(DUAL_ROLE_EMAIL, "not-the-password")

    def test_a_missing_review_bank_is_reported_rather_than_rebuilt(self) -> None:
        BankSampah.objects.filter(pk=REVIEW_OWN_BANK_ID).delete()

        with self.assertRaisesMessage(CommandError, "seed_staging_review_account first"):
            self._seed()

    def test_seed_rejects_invalid_runtime_configuration(self) -> None:
        cases: tuple[tuple[dict[str, object], str, str], ...] = (
            ({"PILAH_ENVIRONMENT": "production"}, CONFIRMATION, "only be seeded in staging"),
            ({"DEBUG": True}, CONFIRMATION, "only be seeded in staging"),
            ({}, "WRONG", f"--confirm={CONFIRMATION}"),
            ({"PILAH_REVIEW_ACCOUNT_PASSWORD": "   "}, CONFIRMATION, "must be configured"),
            (
                {"PILAH_REVIEW_ACCOUNT_PASSWORD": "short"},
                CONFIRMATION,
                "does not meet password requirements",
            ),
        )
        for settings_override, confirmation, message in cases:
            with self.subTest(message=message):
                with override_settings(**settings_override):
                    with self.assertRaisesMessage(CommandError, message):
                        call_command("seed_staging_dual_role_account", f"--confirm={confirmation}")
        self.assertFalse(User.objects.filter(email__in=FIXTURE_EMAILS).exists())

    def test_a_real_account_is_never_rewritten_into_a_fixture(self) -> None:
        User.objects.create_user(
            email=DUAL_ROLE_EMAIL,
            nama="Someone Real",
            role=User.Role.PENGELOLA,
            google_id="google-subject-1",
        )

        with self.assertRaisesMessage(CommandError, "conflicts with existing data"):
            self._seed()

    def test_an_existing_password_account_at_a_fixture_address_is_refused(self) -> None:
        """The takeover this command must not perform.

        An ordinary password account can look exactly like a half-built fixture:
        active, no Google subject, no managed bank, the nasabah role. Nothing
        about its shape says whose it is. Adopting it would reset its password
        to the shared reviewer one, verify it and grant it the fixture roles,
        while its membership at an unrelated bank stayed attached, so every
        reviewer holding that password would reach a stranger's savings. The
        reserved primary key is what tells the two apart, and this row does not
        hold one.
        """
        other_bank = BankSampah.objects.create(
            nama="Bank Sampah Orang Lain",
            no_hp_pic="",
            jenis_organisasi=BankSampah.OrganizationType.MANDIRI,
            status=BankSampah.Status.ACTIVE,
            is_active=True,
        )
        real_user = User.objects.create_user(
            email=DUAL_ROLE_EMAIL,
            nama="Orang Sungguhan",
            role=User.Role.NASABAH,
            roles=[User.Role.NASABAH],
            password="PasswordDiaSendiri-74!",
        )
        membership = Nasabah.objects.create(
            user=real_user,
            bank_sampah=other_bank,
            nomor="NAS-MILIKDIA",
            nama="Orang Sungguhan",
            alamat="Alamat dia",
            no_hp="+6285550000111",
            email=DUAL_ROLE_EMAIL,
            is_active=True,
            status=Nasabah.Status.APPROVED,
        )

        with self.assertRaisesMessage(CommandError, "conflicts with existing data"):
            self._seed()

        real_user.refresh_from_db()
        self.assertTrue(real_user.check_password("PasswordDiaSendiri-74!"))
        self.assertFalse(real_user.check_password(FIXTURE_PASSWORD))
        self.assertFalse(real_user.email_verified)
        self.assertEqual(real_user.roles, [User.Role.NASABAH])
        self.assertIsNone(real_user.bank_sampah_id)
        self.assertFalse(real_user.is_primary_pengelola)
        # Its own membership is untouched, and no fixture row was written.
        membership.refresh_from_db()
        self.assertEqual(membership.bank_sampah_id, other_bank.pk)
        self.assertEqual(Nasabah.objects.filter(user=real_user).count(), 1)
        self.assertFalse(User.objects.filter(pk=DUAL_ROLE_USER_ID).exists())
        self.assertFalse(User.objects.filter(email=TWO_BANK_EMAIL).exists())
        with self.assertRaises(AuthServiceError):
            AuthService.login_with_password(DUAL_ROLE_EMAIL, FIXTURE_PASSWORD)

    def test_a_fixture_row_moved_to_another_address_is_reported(self) -> None:
        """The reserved key alone does not license a rewrite.

        If the address on the fixture row was changed to somebody else's, the
        row is no longer only a fixture. Repairing it would move that address
        onto the shared reviewer password, so refuse instead.
        """
        User.objects.create_user(
            id=DUAL_ROLE_USER_ID,
            email="bukan.fixture@example.com",
            nama="Sudah Dipindah",
            role=User.Role.PENGELOLA,
            roles=[User.Role.PENGELOLA],
            password="PasswordLain-74!",
        )

        with self.assertRaisesMessage(CommandError, "conflicts with existing data"):
            self._seed()

        self.assertFalse(User.objects.filter(email=DUAL_ROLE_EMAIL).exists())

    def test_an_orphaned_membership_is_adopted_and_reactivated(self) -> None:
        """The membership repair path, the counterpart of the user one.

        A membership left behind by an earlier run can be unlinked, switched
        off, or still pending. All three are repairable without touching its
        identity, and the seed has to finish the job rather than leave the
        account unable to see the bank it saves at.
        """
        Nasabah.objects.create(
            id=DUAL_ROLE_MEMBERSHIP_ID,
            user=None,
            bank_sampah=self.review_bank,
            nomor="NAS-ORPHAN",
            nama="Baris Lama",
            alamat="Alamat lama",
            no_hp="+6285550000999",
            email=DUAL_ROLE_EMAIL,
            is_active=False,
            status=Nasabah.Status.PENDING,
        )

        self._seed()

        membership = Nasabah.objects.get(pk=DUAL_ROLE_MEMBERSHIP_ID)
        self.assertEqual(membership.user_id, User.objects.get(email=DUAL_ROLE_EMAIL).pk)
        self.assertTrue(membership.is_active)
        self.assertEqual(membership.status, Nasabah.Status.APPROVED)
        self.assertEqual(membership.bank_sampah_id, REVIEW_OWN_BANK_ID)

    def test_a_membership_owned_by_another_user_is_reported(self) -> None:
        """Identity, not drift: ``user`` is not writable through the API.

        A row at the reserved id that already belongs to a different account
        cannot have come from this command, so it is refused. The address on it
        is a separate matter, covered below.
        """
        someone_else = User.objects.create_user(
            email="orang.lain@example.com",
            nama="Orang Lain",
            role=User.Role.NASABAH,
            roles=[User.Role.NASABAH],
        )
        Nasabah.objects.create(
            id=DUAL_ROLE_MEMBERSHIP_ID,
            user=someone_else,
            bank_sampah=self.review_bank,
            nomor="NAS-ORANGLAIN",
            nama="Orang Lain",
            alamat="Alamat lain",
            no_hp="+6285550000998",
            email="orang.lain@example.com",
            is_active=True,
            status=Nasabah.Status.APPROVED,
        )

        with self.assertRaisesMessage(CommandError, "conflicts with existing data"):
            self._seed()

    def test_a_membership_moved_to_another_bank_is_reported(self) -> None:
        other_bank = BankSampah.objects.create(
            nama="Bank Sampah Lain",
            no_hp_pic="",
            jenis_organisasi=BankSampah.OrganizationType.MANDIRI,
            status=BankSampah.Status.ACTIVE,
            is_active=True,
        )
        Nasabah.objects.create(
            id=DUAL_ROLE_MEMBERSHIP_ID,
            user=None,
            bank_sampah=other_bank,
            nomor="NAS-BANKLAIN",
            nama="Baris Lain",
            alamat="Alamat lain",
            no_hp="+6285550000997",
            email=DUAL_ROLE_EMAIL,
            is_active=True,
            status=Nasabah.Status.APPROVED,
        )

        with self.assertRaisesMessage(CommandError, "conflicts with existing data"):
            self._seed()

    def test_an_edited_membership_address_is_put_back(self) -> None:
        """The same class as the renamed bank, on the membership.

        A pengurus can edit a customer's email, so the seed must not refuse
        over it and fail the next deploy. The reserved id settles ownership;
        the address is the fixture's to restore.
        """
        self._seed()
        membership = Nasabah.objects.get(pk=DUAL_ROLE_MEMBERSHIP_ID)
        membership.email = "diedit.penguji@example.com"
        membership.save(update_fields=["email", "updated_at"])

        self._seed()

        membership.refresh_from_db()
        self.assertEqual(membership.email, DUAL_ROLE_EMAIL)
        self.assertEqual(membership.user_id, User.objects.get(email=DUAL_ROLE_EMAIL).pk)
        self.assertEqual(membership.bank_sampah_id, REVIEW_OWN_BANK_ID)
        self.assertEqual(Nasabah.objects.filter(pk=DUAL_ROLE_MEMBERSHIP_ID).count(), 1)

    def test_two_rows_for_one_fixture_email_are_reported(self) -> None:
        """``email__iexact`` can match more than one row, and then the command
        must refuse rather than pick one and rewrite it."""
        User.objects.create_user(email=DUAL_ROLE_EMAIL, nama="Satu", role=User.Role.PENGELOLA)
        User.objects.create_user(
            email=DUAL_ROLE_EMAIL.upper(), nama="Dua", role=User.Role.PENGELOLA
        )

        with self.assertRaisesMessage(CommandError, "conflicts with existing data"):
            self._seed()

    def test_a_conflicting_bank_of_the_same_id_is_reported(self) -> None:
        """A difference the API cannot produce still refuses.

        ``BankSampahSerializer`` exposes neither ``jenis_organisasi`` nor
        ``parent``, and ``status`` and ``is_active`` are read-only there, so a
        row at the reserved id shaped like this was not built by the fixture.
        A changed name is a different matter and is repaired below.
        """
        BankSampah.objects.create(
            id=DUAL_ROLE_BANK_ID,
            nama=DUAL_ROLE_BANK_NAME,
            no_hp_pic="",
            jenis_organisasi=BankSampah.OrganizationType.INDUK,
            status=BankSampah.Status.ACTIVE,
            is_active=True,
        )

        with self.assertRaisesMessage(CommandError, "conflicts with existing data"):
            self._seed()

    def test_an_inactive_bank_at_the_reserved_id_is_reported(self) -> None:
        BankSampah.objects.create(
            id=TWO_BANK_MANAGED_BANK_ID,
            nama=TWO_BANK_MANAGED_BANK_NAME,
            no_hp_pic="",
            jenis_organisasi=BankSampah.OrganizationType.MANDIRI,
            status=BankSampah.Status.PENDING,
            is_active=False,
        )

        with self.assertRaisesMessage(CommandError, "conflicts with existing data"):
            self._seed()

    def test_a_bank_the_tester_renamed_is_put_back_rather_than_refused(self) -> None:
        """Using the fixture must not break the next deploy.

        The dual-role account is the Pengurus Utama of this bank, so it can
        rename it through ``PUT /api/v1/bank-sampah/me``, and PIL-492 asks for
        exactly that kind of hands-on run. The seed runs after every deploy
        under ``check=True``, so raising here would fail the deployment's seed
        step because somebody used the account as intended. The reserved id
        already settles whose row it is, so put the declared name back.
        """
        self._seed()
        bank = BankSampah.objects.get(pk=DUAL_ROLE_BANK_ID)
        bank.nama = "Bank QA Dua Role (diedit penguji)"
        bank.save(update_fields=["nama", "updated_at"])

        self._seed()

        self.assertEqual(BankSampah.objects.get(pk=DUAL_ROLE_BANK_ID).nama, DUAL_ROLE_BANK_NAME)
        # Still one bank, and the account still resolves its own organisation.
        self.assertEqual(BankSampah.objects.filter(pk=DUAL_ROLE_BANK_ID).count(), 1)
        user = User.objects.get(email=DUAL_ROLE_EMAIL)
        self.assertEqual(
            AuthService.session_bank_data(user, active_role=User.Role.PENGELOLA)[
                "bank_sampah_nama"
            ],
            DUAL_ROLE_BANK_NAME,
        )
