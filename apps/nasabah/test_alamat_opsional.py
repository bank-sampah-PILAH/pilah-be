"""PIL-565: alamat nasabah opsional.

Akun Pengurus tidak pernah diminta alamat, jadi aturan wajib-alamat mengunci
mereka dari "Daftar sebagai Nasabah". Di jalur pengurus, alamat boleh tidak
dikirim (nilai tersimpan dipertahankan) atau dikirim kosong (dikosongkan);
alamat yang diisi tetap minimal 10 karakter.
"""

from typing import Any

from rest_framework.test import APITestCase

from api.models import BankSampah, Nasabah, User

URL = "/api/v1/nasabah"
ALAMAT = "Jl. Anggrek No. 3"
PESAN_TERLALU_PENDEK = ["Alamat minimal 10 karakter"]
TERLALU_PENDEK = ("a", "Jl. Mawar", "  Jl. A    ")


def _payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "nama": "Budi Santoso",
        "jenis_kelamin": "laki-laki",
        "no_hp": "081234567890",
        "email": "budi@example.com",
    }
    payload.update(overrides)
    return payload


class AlamatOpsionalPengurusTests(APITestCase):
    """Pengurus menambah dan mengubah catatan nasabah tanpa alamat."""

    def setUp(self) -> None:
        self.bank = BankSampah.objects.create(nama="Bank Nasabah", alamat="Depok", kota="Depok")
        pengelola = User.objects.create_user(
            email="pengurus@example.test",
            nama="Pengurus",
            bank_sampah=self.bank,
            is_profile_complete=True,
            is_primary_pengelola=True,
        )
        self.client.force_authenticate(pengelola)

    def _tersimpan(self) -> Nasabah:
        return Nasabah.objects.create(
            bank_sampah=self.bank,
            nomor="NAS-001",
            nama="Budi Santoso",
            jenis_kelamin=Nasabah.Gender.MALE,
            no_hp="+6281234567890",
            email="budi@example.com",
            alamat=ALAMAT,
        )

    def _ubah(self, nasabah: Nasabah, method: str, **overrides: object) -> Any:
        """`PUT` mengirim seluruh form, `PATCH` hanya field yang diberikan."""
        body = _payload(**overrides) if method == "put" else overrides
        return getattr(self.client, method)(f"{URL}/{nasabah.id}", body, format="json")

    def test_creates_a_nasabah_when_alamat_is_absent(self) -> None:
        response = self.client.post(URL, _payload(), format="json")

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["alamat"], "")
        self.assertEqual(Nasabah.objects.get(pk=response.data["id"]).alamat, "")

    def test_creates_a_nasabah_when_alamat_is_empty(self) -> None:
        for index, kosong in enumerate(("", "   ")):
            with self.subTest(alamat=kosong):
                body = _payload(
                    alamat=kosong, no_hp=f"08123456789{index}", email=f"n{index}@example.com"
                )

                response = self.client.post(URL, body, format="json")

                self.assertEqual(response.status_code, 201, response.data)
                self.assertEqual(Nasabah.objects.get(pk=response.data["id"]).alamat, "")

    def test_create_keeps_a_filled_alamat_of_ten_characters(self) -> None:
        response = self.client.post(URL, _payload(alamat="Jl. Mawar1"), format="json")

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(Nasabah.objects.get(pk=response.data["id"]).alamat, "Jl. Mawar1")

    def test_create_still_rejects_a_short_alamat(self) -> None:
        for pendek in TERLALU_PENDEK:
            with self.subTest(alamat=pendek):
                response = self.client.post(URL, _payload(alamat=pendek), format="json")

                self.assertEqual(response.status_code, 422, response.data)
                self.assertEqual(response.data["errors"]["alamat"], PESAN_TERLALU_PENDEK)
                self.assertFalse(Nasabah.objects.exists())

    def test_update_keeps_the_alamat_when_it_is_not_sent(self) -> None:
        nasabah = self._tersimpan()
        for method in ("put", "patch"):
            with self.subTest(method=method):
                response = self._ubah(nasabah, method, nama=f"Budi {method}")

                self.assertEqual(response.status_code, 200, response.data)
                nasabah.refresh_from_db()
                self.assertEqual(nasabah.nama, f"Budi {method}")
                self.assertEqual(nasabah.alamat, ALAMAT)

    def test_update_clears_the_alamat_when_sent_empty(self) -> None:
        nasabah = self._tersimpan()
        for method in ("put", "patch"):
            with self.subTest(method=method):
                Nasabah.objects.filter(pk=nasabah.pk).update(alamat=ALAMAT)

                response = self._ubah(nasabah, method, alamat="")

                self.assertEqual(response.status_code, 200, response.data)
                nasabah.refresh_from_db()
                self.assertEqual(nasabah.alamat, "")

    def test_update_still_rejects_a_short_alamat(self) -> None:
        nasabah = self._tersimpan()
        for method in ("put", "patch"):
            for pendek in TERLALU_PENDEK:
                with self.subTest(method=method, alamat=pendek):
                    response = self._ubah(nasabah, method, alamat=pendek)

                    self.assertEqual(response.status_code, 422, response.data)
                    self.assertEqual(response.data["errors"]["alamat"], PESAN_TERLALU_PENDEK)
                    nasabah.refresh_from_db()
                    self.assertEqual(nasabah.alamat, ALAMAT)


class AlamatOpsionalSinkronTests(APITestCase):
    """Alamat akun yang kosong bukan data: catatan bank sampah dipertahankan."""

    def setUp(self) -> None:
        bank = BankSampah.objects.create(nama="Bank Nasabah", alamat="Depok", kota="Depok")
        pengelola = User.objects.create_user(
            email="pengurus@example.test",
            nama="Pengurus",
            bank_sampah=bank,
            is_profile_complete=True,
            is_primary_pengelola=True,
        )
        self.akun = User.objects.create_user(
            email="budi@example.com",
            nama="Budi Santosa Putra",
            role=User.Role.NASABAH,
            jenis_kelamin=User.Gender.MALE,
            no_hp="+6281234567890",
        )
        self.nasabah = Nasabah.objects.create(
            bank_sampah=bank,
            user=self.akun,
            nomor="NAS-001",
            nama="Budi Santoso",
            jenis_kelamin=Nasabah.Gender.MALE,
            no_hp="+6281234567890",
            email="budi@example.com",
            alamat=ALAMAT,
        )
        self.client.force_authenticate(pengelola)
        self.detail_url = f"{URL}/{self.nasabah.id}"

    def _atur_alamat(self, akun: str, catatan: str) -> None:
        User.objects.filter(pk=self.akun.pk).update(alamat=akun)
        Nasabah.objects.filter(pk=self.nasabah.pk).update(alamat=catatan)

    def test_an_empty_account_alamat_is_not_reported_as_a_difference(self) -> None:
        for kosong in ("", "   "):
            with self.subTest(alamat=kosong):
                self._atur_alamat(akun=kosong, catatan=ALAMAT)

                response = self.client.get(self.detail_url)

                self.assertEqual(response.status_code, 200, response.data)
                self.assertEqual(response.data["profil_berbeda"], ["nama"])
                self.assertEqual(response.data["profil_akun"]["alamat"], kosong)

    def test_sync_keeps_the_banks_alamat_when_the_account_has_none(self) -> None:
        for kosong in ("", "   "):
            with self.subTest(alamat=kosong):
                self._atur_alamat(akun=kosong, catatan=ALAMAT)

                response = self.client.post(f"{self.detail_url}/sinkron-profil")

                self.assertEqual(response.status_code, 200, response.data)
                self.assertEqual(response.data["alamat"], ALAMAT)
                self.assertEqual(response.data["profil_berbeda"], [])
                self.nasabah.refresh_from_db()
                self.assertEqual(self.nasabah.alamat, ALAMAT)
                self.assertEqual(self.nasabah.nama, "Budi Santosa Putra")

    def test_a_filled_account_alamat_is_still_a_difference_and_is_copied(self) -> None:
        self._atur_alamat(akun="Jl. Melati No. 99", catatan="")

        before = self.client.get(self.detail_url)
        after = self.client.post(f"{self.detail_url}/sinkron-profil")

        self.assertIn("alamat", before.data["profil_berbeda"])
        self.assertEqual(after.status_code, 200, after.data)
        self.assertEqual(after.data["profil_berbeda"], [])
        self.nasabah.refresh_from_db()
        self.assertEqual(self.nasabah.alamat, "Jl. Melati No. 99")


class AlamatOpsionalProfilAkunTests(APITestCase):
    """Nasabah menyimpan profilnya sendiri: alamat kosong diterima."""

    def setUp(self) -> None:
        self.user = User.objects.create_user(
            email="siti@example.test",
            nama="Siti Aminah",
            role=User.Role.NASABAH,
            alamat=ALAMAT,
        )
        self.client.force_authenticate(self.user)
        self.url = "/api/v1/nasabah/me/profil"

    def test_the_nasabah_can_clear_their_own_alamat(self) -> None:
        response = self.client.patch(self.url, {"alamat": ""}, format="json")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["alamat"], "")
        self.user.refresh_from_db()
        self.assertEqual(self.user.alamat, "")

    def test_the_alamat_is_kept_when_it_is_not_sent(self) -> None:
        response = self.client.patch(self.url, {"nama": "Siti A."}, format="json")

        self.assertEqual(response.status_code, 200, response.data)
        self.user.refresh_from_db()
        self.assertEqual(self.user.alamat, ALAMAT)


class AlamatOpsionalAjukanUlangTests(APITestCase):
    """Ajukan ulang menulis ke baris yang sudah ada, jadi aturannya sama dengan sinkron."""

    def setUp(self) -> None:
        self.bank = BankSampah.objects.create(nama="Bank Nasabah", alamat="Depok", kota="Depok")
        self.akun = User.objects.create_user(
            email="budi@example.com",
            nama="Budi Santosa Putra",
            role=User.Role.NASABAH,
            jenis_kelamin=User.Gender.MALE,
            no_hp="+6281234567890",
            is_profile_complete=True,
        )
        self.client.force_authenticate(self.akun)

    def _ajukan_ulang(self, alamat_akun: str) -> Nasabah:
        """Baris ditolak yang menyimpan alamat, lalu pemiliknya mengajukan lagi."""
        User.objects.filter(pk=self.akun.pk).update(alamat=alamat_akun)
        Nasabah.objects.filter(bank_sampah=self.bank).delete()
        nasabah = Nasabah.objects.create(
            bank_sampah=self.bank,
            user=self.akun,
            nomor="NAS-001",
            nama="Budi Santoso",
            no_hp="+6281234567890",
            email="budi@example.com",
            alamat=ALAMAT,
            status=Nasabah.Status.REJECTED,
        )

        response = self.client.post(
            "/api/v1/onboarding/nasabah", {"bank_sampah_id": str(self.bank.id)}, format="json"
        )

        self.assertEqual(response.status_code, 201, response.data)
        nasabah.refresh_from_db()
        self.assertEqual(response.data["alamat"], nasabah.alamat)
        self.assertEqual(nasabah.status, Nasabah.Status.PENDING)
        self.assertEqual(nasabah.nama, "Budi Santosa Putra")
        return nasabah

    def test_reapply_keeps_the_banks_alamat_when_the_account_has_none(self) -> None:
        for kosong in ("", "   "):
            with self.subTest(alamat=kosong):
                self.assertEqual(self._ajukan_ulang(kosong).alamat, ALAMAT)

    def test_reapply_still_copies_a_filled_account_alamat(self) -> None:
        self.assertEqual(self._ajukan_ulang("Jl. Melati No. 99").alamat, "Jl. Melati No. 99")
