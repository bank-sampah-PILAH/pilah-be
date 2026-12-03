"""Opt-in, route-scoped measurements without request or SQL data."""

import json
import logging
import re
from collections.abc import Callable
from time import perf_counter, time
from typing import Any

from django.db import connection
from django.http import HttpRequest, HttpResponse

logger = logging.getLogger("pilah.burst_timing")
_PREFIX = "/api/v1"
_READS = {
    "/auth/me": "auth_me",
    "/jadwal": "jadwal",
    "/jadwal/calendar-dates": "jadwal_calendar",
    "/nasabah/me/beranda": "nasabah_home",
    "/nasabah/me/saldo": "nasabah_balance",
    "/nasabah/me/riwayat": "nasabah_history",
    "/nasabah/me/bank-sampah": "nasabah_bank",
    "/bank-sampah": "bank_directory",
}
_RECIPIENT_BALANCE = re.compile(r"/nasabah/[a-f0-9-]{36}/saldo")


def _action(method: str | None, path: str) -> str | None:
    if not path.startswith(_PREFIX + "/"):
        return None
    path = path.removeprefix(_PREFIX)
    if method == "POST" and path == "/transaksi":
        return "setoran"
    if method == "GET":
        if _RECIPIENT_BALANCE.fullmatch(path):
            return "recipient_balance"
        return _READS.get(path)
    return None


class BurstTelemetryMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        action = _action(request.method, request.path_info)
        if action is None:
            return self.get_response(request)

        sql_calls = 0
        sql_seconds = 0.0

        def count_execute(
            execute: Callable[..., Any], sql: str, params: Any, many: bool, context: Any
        ) -> Any:
            nonlocal sql_calls, sql_seconds
            started = perf_counter()
            try:
                return execute(sql, params, many, context)
            finally:
                sql_calls += 1
                sql_seconds += perf_counter() - started

        started = perf_counter()
        with connection.execute_wrapper(count_execute):
            response = self.get_response(request)
        app_ms = (perf_counter() - started) * 1000
        if action == "setoran" and response.status_code == 200:
            action = "idempotency_replay"
        logger.info(
            json.dumps(
                {
                    "event": "pilah_burst_timing",
                    "action": action,
                    "status": response.status_code,
                    "end_epoch_s": time(),
                    "app_ms": round(app_ms, 3),
                    "sql_calls": sql_calls,
                    "sql_ms": round(sql_seconds * 1000, 3),
                },
                separators=(",", ":"),
            )
        )
        return response
