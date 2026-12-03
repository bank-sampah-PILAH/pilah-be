import json
from unittest.mock import patch

from django.db import connection
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory, TestCase

from shared_kernel.burst_telemetry import BurstTelemetryMiddleware


class BurstTelemetryTests(TestCase):
    def test_save_and_replay_log_only_fixed_labels_and_counts(self) -> None:
        factory = RequestFactory()
        for status, action in ((201, "setoran"), (200, "idempotency_replay")):
            with self.subTest(status=status):
                response = HttpResponse(b"private-response", status=status)

                def view(request: HttpRequest, response: HttpResponse = response) -> HttpResponse:
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT %s", ["private-parameter"])
                    return response

                request = factory.post(
                    "/api/v1/transaksi?private-query=private-value",
                    {"name": "private-body"},
                    HTTP_AUTHORIZATION="Bearer private-token",
                    HTTP_X_REQUEST_ID="private-id",
                )
                with self.assertLogs("pilah.burst_timing", "INFO") as logs:
                    self.assertIs(BurstTelemetryMiddleware(view)(request), response)
                (record,) = logs.records
                payload = json.loads(record.getMessage())
                self.assertEqual(
                    set(payload),
                    {"event", "action", "status", "app_ms", "sql_calls", "sql_ms", "end_epoch_s"},
                )
                self.assertEqual(payload["action"], action)
                self.assertEqual(payload["status"], status)
                self.assertEqual(payload["sql_calls"], 1)
                self.assertGreaterEqual(payload["app_ms"], payload["sql_ms"])
                self.assertNotIn("private", record.getMessage())

    def test_recipient_id_is_replaced_with_a_fixed_read_label(self) -> None:
        recipient_id = "8fa73d0b-003a-43f9-a356-d4116d066b32"
        middleware = BurstTelemetryMiddleware(lambda request: HttpResponse())
        with self.assertLogs("pilah.burst_timing", "INFO") as logs:
            middleware(RequestFactory().get(f"/api/v1/nasabah/{recipient_id}/saldo"))
        (record,) = logs.records
        self.assertEqual(json.loads(record.getMessage())["action"], "recipient_balance")
        self.assertNotIn(recipient_id, record.getMessage())

    def test_unrelated_requests_do_not_wrap_database_calls(self) -> None:
        response = HttpResponse()
        middleware = BurstTelemetryMiddleware(lambda request: response)
        requests = (
            RequestFactory().get("/api/v1/nasabah/me/riwayat/export-pdf"),
            RequestFactory().get("/healthz"),
            RequestFactory().patch("/api/v1/nasabah/me/beranda"),
        )
        with (
            patch.object(connection, "execute_wrapper") as wrap,
            self.assertNoLogs("pilah.burst_timing", "INFO"),
        ):
            for request in requests:
                self.assertIs(middleware(request), response)
        wrap.assert_not_called()
