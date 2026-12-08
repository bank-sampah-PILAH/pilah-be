"""Optional Sentry monitoring shared by every Django entrypoint."""

import logging
import os

import sentry_sdk
from sentry_sdk.integrations.logging import LoggingIntegration


def configure_sentry(*, debug: bool) -> None:
    dsn = os.getenv("SENTRY_DSN", "").strip()
    if not dsn:
        return

    sentry_sdk.init(
        dsn=dsn,
        environment=os.getenv("SENTRY_ENVIRONMENT")
        or os.getenv("PILAH_ENVIRONMENT")
        or ("development" if debug else "production"),
        release=os.getenv("SENTRY_RELEASE") or None,
        traces_sample_rate=float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "1.0" if debug else "0.1")),
        integrations=[LoggingIntegration(level=logging.INFO, event_level=logging.ERROR)],
        data_collection={
            "user_info": False,
            "http_bodies": [],
            "url_query_params": {"mode": "off"},
            "stack_frame_variables": False,
            "database_query_data": False,
            "cookies": {"mode": "off"},
            "http_headers": {"request": {"mode": "off"}},
        },
    )

