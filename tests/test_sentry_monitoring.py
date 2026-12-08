import os
from unittest import TestCase
from unittest.mock import patch


class SentryMonitoringTests(TestCase):
    def test_enabled_monitoring_uses_environment_and_safe_collection(self) -> None:
        from config.monitoring import configure_sentry

        with (
            patch.dict(
                os.environ,
                {
                    "SENTRY_DSN": "https://public@example.test/1",
                    "SENTRY_ENVIRONMENT": "staging",
                    "SENTRY_RELEASE": "test-release",
                },
                clear=True,
            ),
            patch("sentry_sdk.init") as initialize,
        ):
            configure_sentry(debug=False)

        options = initialize.call_args.kwargs
        self.assertEqual(options["environment"], "staging")
        self.assertEqual(options["release"], "test-release")
        self.assertEqual(options["traces_sample_rate"], 0.1)
        self.assertFalse(options["data_collection"]["user_info"])
        self.assertEqual(options["data_collection"]["http_bodies"], [])
        self.assertEqual(options["data_collection"]["cookies"], {"mode": "off"})
        self.assertEqual(options["data_collection"]["http_headers"]["request"], {"mode": "off"})

    def test_query_values_and_local_variables_are_not_collected(self) -> None:
        from config.monitoring import configure_sentry

        with (
            patch.dict(os.environ, {"SENTRY_DSN": "https://public@example.test/1"}, clear=True),
            patch("sentry_sdk.init") as initialize,
        ):
            configure_sentry(debug=True)

        collection = initialize.call_args.kwargs["data_collection"]
        self.assertEqual(collection["url_query_params"], {"mode": "off"})
        self.assertFalse(collection["stack_frame_variables"])
        self.assertFalse(collection["database_query_data"])

    def test_missing_dsn_leaves_monitoring_disabled(self) -> None:
        from config.monitoring import configure_sentry

        with patch.dict(os.environ, {}, clear=True), patch("sentry_sdk.init") as initialize:
            configure_sentry(debug=False)
        initialize.assert_not_called()

    def test_development_samples_all_traces(self) -> None:
        from config.monitoring import configure_sentry

        with (
            patch.dict(os.environ, {"SENTRY_DSN": "https://public@example.test/1"}, clear=True),
            patch("sentry_sdk.init") as initialize,
        ):
            configure_sentry(debug=True)
        self.assertEqual(initialize.call_args.kwargs["traces_sample_rate"], 1.0)
        self.assertEqual(initialize.call_args.kwargs["environment"], "development")

    def test_production_deployment_preserves_monitoring_configuration(self) -> None:
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        for filename in (".github/workflows/deploy-cloud-run.yml", "scripts/deploy-cloud-run.sh"):
            with self.subTest(filename=filename):
                deployment = (root / filename).read_text()
                self.assertIn("SENTRY_DSN=${SENTRY_DSN}", deployment)
                self.assertIn("SENTRY_ENVIRONMENT=production", deployment)
                self.assertIn("SENTRY_RELEASE=", deployment)
                self.assertIn("SENTRY_TRACES_SAMPLE_RATE=", deployment)
