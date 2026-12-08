import os
from unittest.mock import patch

from django.test import SimpleTestCase


class SentryMonitoringTests(SimpleTestCase):
    def test_enabled_monitoring_uses_environment_and_safe_collection(self):
        from config.monitoring import configure_sentry

        with patch.dict(os.environ, {
            "SENTRY_DSN": "https://public@example.test/1",
            "SENTRY_ENVIRONMENT": "staging",
            "SENTRY_RELEASE": "test-release",
        }, clear=True), patch("sentry_sdk.init") as initialize:
            configure_sentry(debug=False)

        options = initialize.call_args.kwargs
        self.assertEqual(options["environment"], "staging")
        self.assertEqual(options["release"], "test-release")
        self.assertEqual(options["traces_sample_rate"], 0.1)
        self.assertFalse(options["data_collection"]["user_info"])
        self.assertEqual(options["data_collection"]["http_bodies"], [])
        self.assertEqual(options["data_collection"]["cookies"], {"mode": "off"})
        self.assertEqual(options["data_collection"]["http_headers"]["request"], {"mode": "off"})
