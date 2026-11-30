import contextlib
import io
import json
import unittest
from typing import Any, Callable
from unittest.mock import Mock, patch

from tests.load.production import (
    API_CONFIRMATION,
    INSTANCE,
    describe_production_service,
    validate_service,
)
from tests.load.run import sanitize_fixture_result


def service_resource() -> dict[str, Any]:
    return {
        "metadata": {"name": "pilah-be"},
        "spec": {
            "template": {
                "metadata": {"annotations": {"run.googleapis.com/cloudsql-instances": INSTANCE}},
                "spec": {
                    "containers": [
                        {
                            "image": "asia-southeast2-docker.pkg.dev/pilah-app/backend:sha",
                            "env": [
                                {"name": "PILAH_ENVIRONMENT", "value": "production"},
                                {"name": "DJANGO_DEBUG", "value": "false"},
                                {
                                    "name": "DB_ENGINE",
                                    "value": "django.db.backends.postgresql",
                                },
                                {"name": "DB_NAME", "value": "pilah"},
                                {"name": "DB_USER", "value": "pilah"},
                                {"name": "DB_PASSWORD", "value": "fixture-secret"},
                                {"name": "DB_HOST", "value": f"/cloudsql/{INSTANCE}"},
                                {"name": "DB_PORT", "value": "5432"},
                            ],
                        }
                    ]
                },
            }
        },
        "status": {
            "url": "https://pilah-be-abc123-as.a.run.app",
            "latestReadyRevisionName": "pilah-be-00001-abc",
            "latestCreatedRevisionName": "pilah-be-00001-abc",
            "traffic": [{"revisionName": "pilah-be-00001-abc", "percent": 100}],
        },
    }


class ProductionPreflightTests(unittest.TestCase):
    def test_accepts_only_allowlisted_live_service_and_hides_password(self) -> None:
        deployment = validate_service(
            service_resource(), "https://pilah-be-abc123-as.a.run.app/api/v1"
        )

        self.assertEqual(deployment.cloud_sql_instance, INSTANCE)
        self.assertEqual(deployment.revision, "pilah-be-00001-abc")
        self.assertEqual(deployment.db_password, "fixture-secret")
        self.assertNotIn("fixture-secret", repr(deployment.evidence()))
        self.assertNotIn("fixture-secret", repr(deployment))
        self.assertEqual(deployment.evidence()["restart_count"].split(":")[0], "unavailable")
        self.assertEqual(API_CONFIRMATION, "PIL-530-PRODUCTION-ONLY")

    def test_gcloud_preflight_keeps_environment_values_out_of_output(self) -> None:
        output = io.StringIO()
        completed = Mock(returncode=0, stdout=json.dumps(service_resource()), stderr="")

        with (
            patch("tests.load.production.subprocess.run", return_value=completed) as run,
            contextlib.redirect_stdout(output),
        ):
            deployment = describe_production_service()

        self.assertEqual(output.getvalue(), "")
        self.assertNotIn("fixture-secret", repr(deployment.evidence()))
        command = run.call_args.args[0]
        self.assertIn("--project=pilah-app", command)
        self.assertIn("--region=asia-southeast2", command)
        self.assertIn("--format=json", command)

    def test_fixture_output_drops_unapproved_fields_and_checks_run_id(self) -> None:
        result = sanitize_fixture_result(
            {
                "run_id": "pil530-run",
                "customers": 21,
                "history": 1029,
                "password": "fixture-secret",
            },
            "pil530-run",
            "audit",
        )

        self.assertEqual(result, {"run_id": "pil530-run", "customers": 21, "history": 1029})
        with self.assertRaisesRegex(RuntimeError, "mismatched run ID"):
            sanitize_fixture_result({"run_id": "other"}, "pil530-run", "audit")

    def test_rejects_mismatched_service_database_traffic_and_url(self) -> None:
        valid = service_resource()
        mutations: tuple[Callable[[dict[str, Any]], None], ...] = (
            (
                lambda resource: resource["status"].update(
                    url="https://pilah-be-abc123-as.a.run.app?unexpected=yes"
                )
            ),
            (
                lambda resource: resource["status"].update(
                    url="https://pilah-be-abc123-as.a.run.app#unexpected"
                )
            ),
            (lambda resource: resource["metadata"].update(name="other-service")),
            (
                lambda resource: resource["spec"]["template"]["metadata"]["annotations"].update(
                    {"run.googleapis.com/cloudsql-instances": "other:region:instance"}
                )
            ),
            (
                lambda resource: resource["status"].update(
                    latestCreatedRevisionName="pilah-be-00002-next"
                )
            ),
            (
                lambda resource: resource["status"].update(
                    traffic=[{"revisionName": "pilah-be-old", "percent": 100}]
                )
            ),
            (
                lambda resource: resource["spec"]["template"]["spec"]["containers"][0]["env"][
                    3
                ].update(value="other-database")
            ),
            (
                lambda resource: resource["spec"]["template"]["spec"]["containers"][0]["env"][
                    6
                ].update(value="/cloudsql/other:region:instance")
            ),
        )
        for mutate in mutations:
            with self.subTest(mutation=mutate):
                resource = service_resource()
                mutate(resource)
                with self.assertRaises(ValueError):
                    validate_service(resource)

        with self.assertRaisesRegex(ValueError, "Requested API URL"):
            validate_service(valid, "https://other.run.app/api/v1")
