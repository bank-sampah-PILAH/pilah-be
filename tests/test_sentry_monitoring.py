import os
from unittest.mock import patch

from unittest import TestCase


class SentryMonitoringTests(TestCase):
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


    def test_query_values_and_local_variables_are_not_collected(self):
        from config.monitoring import configure_sentry

        with patch.dict(os.environ, {"SENTRY_DSN": "https://public@example.test/1"}, clear=True), patch("sentry_sdk.init") as initialize:
            configure_sentry(debug=True)

        collection = initialize.call_args.kwargs["data_collection"]
        self.assertEqual(collection["url_query_params"], {"mode": "off"})
        self.assertFalse(collection["stack_frame_variables"])
        self.assertFalse(collection["database_query_data"])
