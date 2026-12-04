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
