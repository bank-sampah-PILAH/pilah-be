"""Staging fixtures for PIL-492's multi-role acceptance criteria.

PIL-492 asks for the one-role and two-role scenarios to be verified *on
staging*, and the absorbed PIL-495 asks for each scenario's result to be
recorded. Neither was runnable before: ``seed_testing_data`` creates only
single-role accounts and gives them no password at all (they sign in with
Google), and ``seed_staging_review_account`` creates password accounts that are
single-role and share one bank sampah. So the case CPBI-02 is about, one
account holding two roles across two organisations, could not be exercised by
hand.

Two fixtures are seeded here, each with one job.

``pilah.dualrole@pilah.com`` is the Pengurus Utama of its own bank sampah and
an approved Nasabah of the reviewers' bank. Switching its role moves it between
two different organisations, which is what the refusal criteria are about: in
nasabah mode it must not reach the bank it manages, and in pengelola mode it
must not see its own savings elsewhere.

``pilah.duabank@pilah.com`` also manages a bank of its own, but holds approved
memberships at *two* others. ``AuthService.session_bank_data`` deliberately
answers with all three bank fields null for that account rather than guessing
one, so this fixture is how the consequences of that null are inspected on a
real screen.

It manages a bank deliberately. An account with two memberships and no managed
bank would answer null too, for the uninteresting reason that it has nothing to
inherit, and could not tell a correct refusal apart from a fallback that quietly
reached for the managed bank. Here a leak would surface a bank name, so the null
means what it says.

Both fixtures are marked ``email_verified`` rather than being added to
``PILAH_EMAIL_VERIFICATION_EXEMPT_EMAILS``. ``AuthService.login_with_password``
passes an account whose row is verified *or* whose address is exempt, so the
two seeds that came before this one take the allowlist route and need a Fly
secret updated before they work. Writing the flag on the row keeps this command
self-contained, which matters for a fixture nobody should have to configure an
environment to get, and it is also the narrower of the two: it marks these two
synthetic rows, where an exemption would waive verification for the address
however the account came to exist.

Nothing outside the repository is required, so there is no half-seeded state to
guard against. A data conflict still raises, because that means something real
is wrong with the environment, and a real account is never rewritten into a
fixture.

That last rule needs an owner, not a resemblance. Each fixture user is pinned
to a reserved primary key, the way the banks and memberships below already are,
and only a row holding one of those keys is ever repaired. Matching the address
is not enough: this command runs after every staging deploy and rewrites the
password it finds to the shared reviewer one, so treating a stranger's account
as a fixture would hand that account and whatever it is a member of to anyone
holding that password. An existing account at a fixture address is therefore
refused rather than adopted.

Ownership settled, drift is repaired instead of refused. A reserved row can
legitimately differ from its declared shape, because QA is expected to use
these accounts: a pengurus can rename the bank they manage and edit a
membership's address through the API. The seed runs after every deploy under
``check=True``, so raising on an edit the product allows would turn using the
fixture into a failed deployment step. Only differences the API cannot produce,
such as an organisation type, a parent, a deactivated bank, or a membership
pointing at another bank or user, still raise.

A fixture user's own address is in that second group, unlike a membership's.
``email`` is read-only on ``UserProfileSerializer``, so the API cannot move it,
and a reserved row whose address has moved is refused rather than repaired. A
difference in case alone is tolerated, because the comparison lowers both
sides. If the address really does move, which takes a direct database edit,
the refusal fails the deploy's seed step and the row has to be put back by
hand; nothing here will repair it.
"""

from argparse import ArgumentParser
from uuid import UUID

from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from api.management.commands.seed_staging_review_account import (
    REVIEW_OWN_BANK_ID,
    REVIEW_OWN_BANK_NAME,
)
from api.models import BankSampah, Nasabah, User

CONFIRMATION = "SEED-PILAH-STAGING-DUAL-ROLE-ACCOUNT"

DUAL_ROLE_EMAIL = "pilah.dualrole@pilah.com"
DUAL_ROLE_NAME = "Demo Dua Role PILAH"
DUAL_ROLE_PHONE = "+6285550000492"
DUAL_ROLE_ADDRESS = "Alamat demo untuk akun dua role PILAH"

TWO_BANK_EMAIL = "pilah.duabank@pilah.com"
TWO_BANK_NAME = "Demo Dua Bank PILAH"
TWO_BANK_PHONE = "+6285550000494"
TWO_BANK_ADDRESS = "Alamat demo untuk akun dua bank PILAH"

# The dual-role account's own bank. It is Pengurus Utama here, so this has to be
# a bank of its own: the reviewers' bank already has one primary pengelola and
# migration 0040 allows exactly one per bank.
DUAL_ROLE_BANK_ID = UUID("00000000-0000-4000-8000-000000000492")
DUAL_ROLE_BANK_NAME = "Bank Sampah PILAH Dua Role"

# The two-bank account's own bank, for the same one-primary-per-bank reason.
TWO_BANK_MANAGED_BANK_ID = UUID("00000000-0000-4000-8000-000000000496")
TWO_BANK_MANAGED_BANK_NAME = "Bank Sampah PILAH Dua Bank"

# The fixture users' own reserved keys. A real account gets a random ``uuid4``
# from the model default, so a row holding one of these can only have come from
# an earlier run of this command. That is what makes repair safe.
DUAL_ROLE_USER_ID = UUID("00000000-0000-4000-8000-000000000497")
TWO_BANK_USER_ID = UUID("00000000-0000-4000-8000-000000000498")

# The membership numbers deliberately do not follow the ``NAS-0001`` shape, and
# nothing reads them as a number. ``Nasabah.nomor_berikut`` is the only code
# that parses the numeric part, and it filters on ``^NAS-\d+$`` first, so a
# fixture row never enters its ``max()`` and can never consume a number a real
# nasabah would be given. ``AuthService._next_nasabah_nomor`` counts rows
# instead of parsing them. Reporting carries ``nomor`` as text throughout:
# ``_excel_text`` in ``reporting.exporter``, a statement cell in
# ``reporting.render``, and the ``Riwayat_Aktivitas_<nomor>.pdf`` filename.
# A name that reads as a fixture is therefore the safer choice here, the same
# one ``seed_staging_review_account`` makes with ``NAS-REVIEWER``.
DUAL_ROLE_MEMBERSHIP_ID = UUID("00000000-0000-4000-8000-000000000493")
DUAL_ROLE_MEMBERSHIP_NUMBER = "NAS-DUALROLE"

TWO_BANK_REVIEW_MEMBERSHIP_ID = UUID("00000000-0000-4000-8000-000000000494")
TWO_BANK_OWN_MEMBERSHIP_ID = UUID("00000000-0000-4000-8000-000000000495")
TWO_BANK_MEMBERSHIP_NUMBER = "NAS-DUABANK"

IDENTITY_CONFLICT = "Staging dual-role fixture identity conflicts with existing data"


class Command(BaseCommand):
    help = "Create the staging multi-role QA accounts for PIL-492."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--confirm", required=True)

    def handle(self, *args: object, **options: object) -> None:
        self._validate_runtime(str(options["confirm"]))

        password = settings.PILAH_REVIEW_ACCOUNT_PASSWORD
        with transaction.atomic():
            review_bank = self._require_review_bank()
            dual_role_bank = self._ensure_bank(DUAL_ROLE_BANK_ID, DUAL_ROLE_BANK_NAME)
            two_bank_managed = self._ensure_bank(
                TWO_BANK_MANAGED_BANK_ID, TWO_BANK_MANAGED_BANK_NAME
            )

            dual_role = self._ensure_user(
                user_id=DUAL_ROLE_USER_ID,
                email=DUAL_ROLE_EMAIL,
                name=DUAL_ROLE_NAME,
                role=User.Role.PENGELOLA,
                roles=[User.Role.PENGELOLA, User.Role.NASABAH],
                bank=dual_role_bank,
                is_primary=True,
                no_hp=DUAL_ROLE_PHONE,
                alamat=DUAL_ROLE_ADDRESS,
                password=password,
            )
            self._ensure_membership(
                membership_id=DUAL_ROLE_MEMBERSHIP_ID,
                user=dual_role,
                bank=review_bank,
                nomor=DUAL_ROLE_MEMBERSHIP_NUMBER,
                nama=DUAL_ROLE_NAME,
                email=DUAL_ROLE_EMAIL,
                no_hp=DUAL_ROLE_PHONE,
                alamat=DUAL_ROLE_ADDRESS,
            )

            two_bank = self._ensure_user(
                user_id=TWO_BANK_USER_ID,
                email=TWO_BANK_EMAIL,
                name=TWO_BANK_NAME,
                role=User.Role.NASABAH,
                roles=[User.Role.PENGELOLA, User.Role.NASABAH],
                bank=two_bank_managed,
                is_primary=True,
                no_hp=TWO_BANK_PHONE,
                alamat=TWO_BANK_ADDRESS,
                password=password,
            )
            for membership_id, bank in (
                (TWO_BANK_REVIEW_MEMBERSHIP_ID, review_bank),
                (TWO_BANK_OWN_MEMBERSHIP_ID, dual_role_bank),
            ):
                self._ensure_membership(
                    membership_id=membership_id,
                    user=two_bank,
                    bank=bank,
                    nomor=TWO_BANK_MEMBERSHIP_NUMBER,
                    nama=TWO_BANK_NAME,
                    email=TWO_BANK_EMAIL,
                    no_hp=TWO_BANK_PHONE,
                    alamat=TWO_BANK_ADDRESS,
                )

        self.stdout.write(self.style.SUCCESS("Staging PIL-492 dual-role QA accounts are ready."))

    @staticmethod
    def _validate_runtime(confirmation: str) -> None:
        if settings.PILAH_ENVIRONMENT != "staging" or settings.DEBUG:
            raise CommandError(
                "The dual-role fixtures can only be seeded in staging with DEBUG=false"
            )
        if confirmation != CONFIRMATION:
            raise CommandError(f"Pass --confirm={CONFIRMATION} to seed the dual-role fixtures")
        password = settings.PILAH_REVIEW_ACCOUNT_PASSWORD
        if not password.strip():
            raise CommandError("PILAH_REVIEW_ACCOUNT_PASSWORD must be configured on Fly staging")
        try:
            validate_password(password)
        except ValidationError as exc:
            raise CommandError(
                "PILAH_REVIEW_ACCOUNT_PASSWORD does not meet password requirements"
            ) from exc

    @staticmethod
    def _require_review_bank() -> BankSampah:
        """The reviewers' active bank, created by seed_staging_review_account.

        That command runs immediately before this one in
        ``scripts/seed_staging.py`` and raises rather than skipping, so a
        missing bank here means the pipeline order changed. Say so instead of
        quietly building a second one.
        """
        bank = BankSampah.objects.select_for_update().filter(pk=REVIEW_OWN_BANK_ID).first()
        if bank is None:
            raise CommandError(
                f"{REVIEW_OWN_BANK_NAME} is missing: run seed_staging_review_account first"
            )
        return bank

    @staticmethod
    def _ensure_bank(bank_id: UUID, nama: str) -> BankSampah:
        # A fixture bank is created ACTIVE and ``is_active`` outright, skipping
        # the registration and approval flow a real bank sampah goes through.
        # That is the one shape here the API would not have produced, and it is
        # deliberate: ``IsActivePengelola`` requires both of those, so a bank
        # left pending would refuse every pengurus endpoint the role-switch
        # scenarios exist to exercise. It is also why the guard below treats a
        # non-active status as a conflict rather than drift to repair.
        bank = BankSampah.objects.select_for_update().filter(pk=bank_id).first()
        if bank is None:
            return BankSampah.objects.create(
                id=bank_id,
                nama=nama,
                alamat="Alamat sintetis untuk QA dua role PILAH",
                kota="Depok",
                no_hp_pic="",
                jenis_organisasi=BankSampah.OrganizationType.MANDIRI,
                status=BankSampah.Status.ACTIVE,
                is_active=True,
            )
        # None of these is reachable through the API: ``BankSampahSerializer``
        # exposes neither ``jenis_organisasi`` nor ``parent``, and ``status``
        # and ``is_active`` are read-only there. So any of them differing means
        # something other than this fixture built the row.
        if (
            bank.jenis_organisasi != BankSampah.OrganizationType.MANDIRI
            or bank.parent_id is not None
            or bank.status != BankSampah.Status.ACTIVE
            or not bank.is_active
        ):
            raise CommandError(IDENTITY_CONFLICT)
        # The name is different: a pengurus can change it through
        # ``PUT /api/v1/bank-sampah/me``, and the fixture user is the Pengurus
        # Utama of this bank, so renaming it is a normal thing for a tester to
        # try. Put the declared name back rather than refuse. Refusing would
        # fail the deploy's seed step, which runs ``check=True``, over an edit
        # the product allows, and the reserved id has already established that
        # this row is the fixture's.
        if bank.nama != nama:
            bank.nama = nama
            bank.save(update_fields=["nama", "updated_at"])
        return bank

    @staticmethod
    def _ensure_user(
        *,
        user_id: UUID,
        email: str,
        name: str,
        role: str,
        roles: list[str],
        bank: BankSampah | None,
        is_primary: bool,
        no_hp: str,
        alamat: str,
        password: str,
    ) -> User:
        # Ownership before anything else. Any row at this address that is not
        # the reserved one belongs to somebody else, whatever it looks like:
        # ``email`` is unique only case-sensitively, so this also catches the
        # second row that an address differing in case can leave behind.
        if User.objects.filter(email__iexact=email).exclude(pk=user_id).exists():
            raise CommandError(IDENTITY_CONFLICT)

        user = User.objects.select_for_update().filter(pk=user_id).first()
        if user is None:
            return User.objects.create_user(
                id=user_id,
                email=email,
                nama=name,
                role=role,
                roles=list(roles),
                is_profile_complete=True,
                email_verified=True,
                password=password,
                bank_sampah=bank,
                is_primary_pengelola=is_primary,
                no_hp=no_hp,
                alamat=alamat,
            )

        # The key proves an earlier run created this row, but not that it is
        # still only a fixture. A moved address, a Google subject, admin rights,
        # a deactivation or a bank other than the fixture's all mean something
        # outside this command has claimed it, so leave it alone and say so.
        expected_bank_id = bank.pk if bank is not None else None
        if (
            user.email.lower() != email
            or user.google_id is not None
            or user.is_staff
            or user.is_superuser
            or not user.is_active
            or user.bank_sampah_id not in (None, expected_bank_id)
        ):
            raise CommandError(IDENTITY_CONFLICT)

        fields = Command._repair_fixture_fields(
            user,
            name=name,
            role=role,
            roles=roles,
            bank=bank,
            is_primary=is_primary,
            no_hp=no_hp,
            alamat=alamat,
        )
        if not user.check_password(password):
            user.set_password(password)
            fields.append("password")
        if fields:
            user.save(update_fields=[*fields, "updated_at"])
        return user

    @staticmethod
    def _repair_fixture_fields(
        user: User,
        *,
        name: str,
        role: str,
        roles: list[str],
        bank: BankSampah | None,
        is_primary: bool,
        no_hp: str,
        alamat: str,
    ) -> list[str]:
        """Bring an existing fixture row back to its declared shape.

        Returns the names to pass as ``update_fields``. Split out of
        ``_ensure_user`` to keep that one readable: the repairs are a list of
        independent field rules, and reading them as one is easier than reading
        them threaded through the lookup and the identity guard.
        """
        fields: list[str] = []
        # ``roles`` is repaired before any membership is written: Nasabah.clean
        # refuses a membership whose user does not already hold the nasabah
        # role, and the dual-role account gains its membership in the same
        # transaction. Compared as sets so a reordering is not a write.
        if sorted(user.roles or []) != sorted(roles):
            user.roles = list(roles)
            fields.append("roles")
        if bank is not None and user.bank_sampah_id != bank.pk:
            user.bank_sampah = bank
            fields.append("bank_sampah")
        # Fields the fixture owns outright, so any other value is repaired.
        for attribute, declared in (
            ("role", role),
            ("is_primary_pengelola", is_primary),
            ("is_profile_complete", True),
            ("email_verified", True),
        ):
            if getattr(user, attribute) != declared:
                setattr(user, attribute, declared)
                fields.append(attribute)
        # Fields a human may have filled in on staging, so only a blank is
        # filled and an existing value is left alone.
        for attribute, declared in (("nama", name), ("no_hp", no_hp), ("alamat", alamat)):
            if not getattr(user, attribute):
                setattr(user, attribute, declared)
                fields.append(attribute)
        return fields

    @staticmethod
    def _ensure_membership(
        *,
        membership_id: UUID,
        user: User,
        bank: BankSampah,
        nomor: str,
        nama: str,
        email: str,
        no_hp: str,
        alamat: str,
    ) -> None:
        membership = Nasabah.objects.select_for_update().filter(pk=membership_id).first()
        if membership is None:
            Nasabah.objects.create(
                id=membership_id,
                user=user,
                bank_sampah=bank,
                nomor=nomor,
                nama=nama,
                alamat=alamat,
                no_hp=no_hp,
                email=email,
                is_active=True,
                status=Nasabah.Status.APPROVED,
            )
            return
        # The bank and the owning user are identity: neither is writable
        # through ``NasabahSerializer``, so a row at the reserved id pointing
        # somewhere else was not built by this command.
        if membership.bank_sampah_id != bank.pk or membership.user_id not in (None, user.pk):
            raise CommandError(IDENTITY_CONFLICT)

        fields: list[str] = []
        if membership.user_id is None:
            membership.user = user
            fields.append("user")
        # The address on the membership is editable by a pengurus, the same
        # way the bank's name is, so it is repaired rather than refused.
        if membership.email.lower() != email:
            membership.email = email
            fields.append("email")
        if not membership.is_active:
            membership.is_active = True
            fields.append("is_active")
        if membership.status != Nasabah.Status.APPROVED:
            membership.status = Nasabah.Status.APPROVED
            fields.append("status")
        if fields:
            membership.save(update_fields=[*fields, "updated_at"])
