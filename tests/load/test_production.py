import io
import stat
import unittest
import urllib.error
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from tests.load import production


def service_resource() -> dict[str, object]:
    return {
        "metadata": {"name": "pilah-be"},
        "spec": {
            "template": {
                "metadata": {
                    "annotations": {"run.googleapis.com/cloudsql-instances": production.INSTANCE}
                },
                "spec": {
                    "containers": [
                        {
                            "image": "asia-southeast2-docker.pkg.dev/pilah-app/backend:test",
                            "env": [
                                {"name": "PILAH_ENVIRONMENT", "value": "production"},
                                {"name": "DJANGO_DEBUG", "value": "false"},
                                {
                                    "name": "DB_ENGINE",
                                    "value": "django.db.backends.postgresql",
                                },
                                {"name": "DB_NAME", "value": "pilah"},
                                {"name": "DB_USER", "value": "pilah"},
                                {"name": "DB_PASSWORD", "value": "test-only-password"},
                                {
                                    "name": "DB_HOST",
                                    "value": f"/cloudsql/{production.INSTANCE}",
                                },
                                {"name": "DB_PORT", "value": "5432"},
                            ],
                        }
                    ]
                },
            }
        },
        "status": {
            "url": "https://pilah-be-test.as.a.run.app",
            "latestReadyRevisionName": "pilah-be-00001-test",
            "latestCreatedRevisionName": "pilah-be-00001-test",
            "traffic": [{"revisionName": "pilah-be-00001-test", "percent": 100}],
        },
    }


def sample_series() -> dict[str, object]:
    return {
        "metric": {"labels": {"metric": "request"}},
        "resource": {"labels": {"service": "pilah-be"}},
        "points": [
            {
                "interval": {"startTime": "start", "endTime": "end"},
                "value": {"doubleValue": 0.5},
            }
        ],
    }


def enter_database_environment(deployment: production.ProductionDeployment) -> dict[str, str]:
    return production.production_database_environment(deployment).__enter__()


class ProductionDeploymentTests(unittest.TestCase):
    def test_rejects_non_object_resource(self) -> None:
        with self.assertRaisesRegex(ValueError, "service identity"):
            production.validate_service([])  # type: ignore[arg-type]

    def test_preflight_suppresses_command_failures_and_rejects_invalid_json(self) -> None:
        with patch("tests.load.production.subprocess.run", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(RuntimeError, "Could not inspect"):
                production.describe_production_service()

        with patch(
            "tests.load.production.subprocess.run",
            return_value=Mock(returncode=1, stdout="", stderr="secret"),
        ):
            with self.assertRaisesRegex(RuntimeError, "diagnostic output was suppressed") as caught:
                production.describe_production_service()
            self.assertNotIn("secret", str(caught.exception))

        with patch(
            "tests.load.production.subprocess.run",
            return_value=Mock(returncode=0, stdout="not-json", stderr=""),
        ):
            with self.assertRaisesRegex(RuntimeError, "response was invalid"):
                production.describe_production_service()

        with patch(
            "tests.load.production.subprocess.run",
            return_value=Mock(returncode=0, stdout="{}", stderr=""),
        ):
            with self.assertRaisesRegex(ValueError, "service identity"):
                production.describe_production_service()

    def test_cloud_sql_environment_is_allowlisted_and_proxy_is_stopped(self) -> None:
        deployment = production.validate_service(service_resource())
        proxy = Mock()
        proxy.poll.return_value = None
        socket_root: Path | None = None

        with (
            patch.dict(
                "os.environ",
                {
                    "PATH": "/test/path",
                    "PYTHONPATH": "/tmp/untrusted",
                    "UNRELATED_SECRET": "hidden",
                },
                clear=True,
            ),
            patch.object(Path, "exists", return_value=True),
            patch("tests.load.production.subprocess.Popen", return_value=proxy) as popen,
        ):
            with production.production_database_environment(deployment) as environment:
                socket_root = Path(environment["DB_HOST"]).parent
                self.assertEqual(environment["PATH"], "/test/path")
                self.assertNotIn("PYTHONPATH", environment)
                self.assertNotIn("UNRELATED_SECRET", environment)
                self.assertNotEqual(socket_root, Path("/tmp/pil530-cloud-sql"))
                self.assertEqual(socket_root.parent, Path("/tmp"))
                self.assertEqual(stat.S_IMODE(socket_root.stat().st_mode), 0o700)
                self.assertEqual(environment["DB_HOST"], str(socket_root / production.INSTANCE))
                self.assertEqual(environment["DB_PASSWORD"], "test-only-password")
                self.assertEqual(environment["PYTHON_DOTENV_DISABLED"], "1")

            proxy_args = popen.call_args.args[0]
            self.assertEqual(proxy_args[:3], ["cloud-sql-proxy", "--unix-socket", str(socket_root)])
            self.assertFalse(popen.call_args.kwargs["shell"])
            proxy.terminate.assert_called_once_with()
            proxy.wait.assert_called_once_with(timeout=10)
        self.assertIsNotNone(socket_root)
        assert socket_root is not None
        self.assertFalse(socket_root.exists())

    def test_proxy_cleanup_kills_process_after_timeout(self) -> None:
        deployment = production.validate_service(service_resource())
        proxy = Mock()
        proxy.poll.return_value = None
        proxy.wait.side_effect = [TimeoutExpired(["cloud-sql-proxy"], timeout=10), None]

        with (
            patch.object(Path, "exists", return_value=True),
            patch("tests.load.production.subprocess.Popen", return_value=proxy),
        ):
            with production.production_database_environment(deployment):
                pass

        proxy.terminate.assert_called_once_with()
        proxy.kill.assert_called_once_with()
        self.assertEqual(proxy.wait.call_count, 2)

    def test_cloud_sql_proxy_failures_never_yield_database_environment(self) -> None:
        deployment = production.validate_service(service_resource())
        with (
            patch("tests.load.production.subprocess.Popen", side_effect=OSError("missing")),
        ):
            with self.assertRaisesRegex(RuntimeError, "no production DB was contacted"):
                enter_database_environment(deployment)

        exited_proxy = Mock()
        exited_proxy.poll.return_value = 1
        with (
            patch.object(Path, "exists", return_value=False),
            patch("tests.load.production.subprocess.Popen", return_value=exited_proxy),
        ):
            with self.assertRaisesRegex(RuntimeError, "exited before creating its socket"):
                enter_database_environment(deployment)

    def test_cloud_sql_proxy_timeout_and_existing_socket_fail_closed(self) -> None:
        deployment = production.validate_service(service_resource())
        proxy = Mock()
        proxy.poll.return_value = None

        with (
            patch.object(Path, "exists", return_value=False),
            patch("tests.load.production.subprocess.Popen", return_value=proxy),
            patch("tests.load.production.time.sleep"),
        ):
            with self.assertRaisesRegex(RuntimeError, "did not open the allowlisted socket"):
                enter_database_environment(deployment)
        self.assertEqual(proxy.poll.call_count, 40)

    def test_cloud_sql_proxy_refuses_unavailable_or_shared_socket_directories(self) -> None:
        deployment = production.validate_service(service_resource())
        with (
            patch(
                "tests.load.production.tempfile.TemporaryDirectory",
                side_effect=OSError("temp directory unavailable"),
            ),
            patch("tests.load.production.subprocess.Popen") as popen,
            self.assertRaisesRegex(
                RuntimeError, "Could not create a private Cloud SQL socket directory"
            ),
        ):
            enter_database_environment(deployment)
        popen.assert_not_called()

        missing_root = Path("/tmp/pil530-cloud-sql-missing")
        with (
            patch(
                "tests.load.production.tempfile.TemporaryDirectory",
                return_value=nullcontext(str(missing_root)),
            ),
            patch("tests.load.production.subprocess.Popen") as popen,
            self.assertRaisesRegex(RuntimeError, "socket directory was not private"),
        ):
            enter_database_environment(deployment)
        popen.assert_not_called()

        with TemporaryDirectory(prefix="pil530-cloud-sql-") as root:
            socket_root = Path(root)
            socket_root.chmod(0o777)
            try:
                with (
                    patch(
                        "tests.load.production.tempfile.TemporaryDirectory",
                        return_value=nullcontext(root),
                    ),
                    patch("tests.load.production.subprocess.Popen") as popen,
                    self.assertRaisesRegex(RuntimeError, "socket directory was not private"),
                ):
                    enter_database_environment(deployment)
                popen.assert_not_called()
            finally:
                socket_root.chmod(0o700)


class ProductionMetricsTests(unittest.TestCase):
    def test_monitoring_filters_use_metric_resource_ids_not_proxy_names(self) -> None:
        filters = production.METRIC_FILTERS
        sql_filters = [value for key, value in filters.items() if key.startswith("cloud_sql_")]
        self.assertTrue(sql_filters)
        for value in sql_filters:
            self.assertIn('resource.type="cloudsql_database"', value)
            self.assertIn('resource.labels.project_id="pilah-app"', value)
            self.assertIn('resource.labels.database_id="pilah-app:pilah-postgres"', value)
            self.assertIn('resource.labels.region="asia-southeast2"', value)
            self.assertNotIn(production.INSTANCE, value)
        self.assertEqual(len(sql_filters), 5)
        self.assertIn("request_latency/pending", filters["cloud_run_pending_latency"])
        self.assertIn("request_latency/user_execution", filters["cloud_run_user_execution_latency"])

    def test_cloud_run_latency_distributions_survive_series_cleaning(self) -> None:
        start = datetime(2026, 12, 1, tzinfo=timezone.utc)
        metric_names = (
            "cloud_run_pending_latency",
            "cloud_run_user_execution_latency",
        )
        distribution = {
            "distributionValue": {
                "count": "3",
                "mean": 12.5,
                "bucketOptions": {"explicitBuckets": {"bounds": [10.0, 20.0]}},
                "bucketCounts": ["1", "2", "0"],
            }
        }
        series = {
            "metric": {"labels": {}},
            "resource": {"labels": {"revision_name": "pilah-be-00001-test"}},
            "points": [
                {
                    "interval": {"startTime": "start", "endTime": "end"},
                    "value": distribution,
                }
            ],
        }
        responses = [
            {"timeSeries": [series] if name in metric_names else []}
            for name in production.METRIC_FILTERS
        ]
        with (
            patch(
                "tests.load.production.subprocess.run",
                return_value=Mock(returncode=0, stdout="test-token\n"),
            ),
            patch.object(production, "_read_metric_page", side_effect=responses) as read_page,
        ):
            collected = production.collect_metrics(
                start, start + timedelta(minutes=5), revision="pilah-be-00001-test"
            )

        self.assertEqual(read_page.call_count, len(production.METRIC_FILTERS))
        for name in metric_names:
            metric = collected["metrics"][name]
            self.assertEqual(metric["status"], "sampled")
            self.assertEqual(metric["series"][0]["points"][0]["value"], distribution)

    def test_monitoring_revision_filter_rejects_filter_syntax(self) -> None:
        with self.assertRaisesRegex(ValueError, "revision name is invalid"):
            production.collect_metrics(
                datetime(2026, 12, 1, tzinfo=timezone.utc), revision='revision" OR true'
            )

    def test_monitoring_page_is_authenticated_and_handles_pagination_parameter(self) -> None:
        response = io.BytesIO(b'{"timeSeries":[]}')
        with patch(
            "tests.load.production.urllib.request.urlopen", return_value=response
        ) as urlopen:
            self.assertEqual(
                production._read_metric_page("test-token", "metric-filter", "start", "end", "next"),
                {"timeSeries": []},
            )

        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer test-token")
        self.assertIn("pageToken=next", request.full_url)

        with patch("tests.load.production.urllib.request.urlopen", return_value=io.BytesIO(b"[]")):
            with self.assertRaisesRegex(RuntimeError, "invalid metrics response"):
                production._read_metric_page("test-token", "filter", "start", "end")

    def test_collect_metrics_handles_missing_token_pagination_and_unavailable_series(self) -> None:
        start = datetime(2026, 12, 1, tzinfo=timezone.utc)
        with patch(
            "tests.load.production.subprocess.run",
            return_value=Mock(returncode=1, stdout="", stderr=""),
        ):
            unavailable = production.collect_metrics(start)
        self.assertEqual(
            unavailable["status"], "unavailable: could not obtain Cloud Monitoring credentials"
        )

        with patch(
            "tests.load.production.subprocess.run",
            return_value=Mock(returncode=0, stdout="  ", stderr=""),
        ):
            unavailable = production.collect_metrics(start)
        self.assertEqual(
            unavailable["status"], "unavailable: could not obtain Cloud Monitoring credentials"
        )

        responses: list[dict[str, object] | urllib.error.URLError] = [
            {"timeSeries": [sample_series()], "nextPageToken": "page-2"},
            {"timeSeries": [sample_series()]},
            urllib.error.URLError("unavailable"),
        ]
        responses.extend({"timeSeries": []} for _ in range(len(production.METRIC_FILTERS) - 2))
        with (
            patch(
                "tests.load.production.subprocess.run",
                return_value=Mock(returncode=0, stdout="test-token\n"),
            ),
            patch.object(production, "_read_metric_page", side_effect=responses) as read_page,
        ):
            collected = production.collect_metrics(
                start, start + timedelta(minutes=5), revision="pilah-be-00001-abc"
            )

        self.assertEqual(collected["status"], "collected")
        metric_rows = collected["metrics"]
        first_name, second_name = list(production.METRIC_FILTERS)[:2]
        self.assertEqual(metric_rows[first_name]["status"], "sampled")
        self.assertEqual(len(metric_rows[first_name]["series"]), 2)
        self.assertEqual(metric_rows[second_name], {"status": "unavailable", "series": []})
        self.assertTrue(
            all(row["status"] == "no samples returned" for row in list(metric_rows.values())[2:])
        )
        self.assertEqual(read_page.call_count, len(production.METRIC_FILTERS) + 1)
        cloud_run_filters = [
            call.args[1]
            for call in read_page.call_args_list
            if 'resource.type="cloud_run_revision"' in call.args[1]
        ]
        self.assertTrue(cloud_run_filters)
        self.assertTrue(
            all(
                'resource.labels.revision_name="pilah-be-00001-abc"' in value
                for value in cloud_run_filters
            )
        )
        first_call = read_page.call_args_list[1]
        self.assertEqual(first_call.args[-1], "page-2")

    def test_recent_metrics_requests_last_five_minutes(self) -> None:
        with patch.object(
            production, "collect_metrics", return_value={"status": "collected"}
        ) as collect:
            result = production.recent_metrics()

        self.assertEqual(result, {"status": "collected"})
        start = collect.call_args.args[0]
        self.assertLessEqual(datetime.now(timezone.utc) - start, timedelta(minutes=5, seconds=1))
