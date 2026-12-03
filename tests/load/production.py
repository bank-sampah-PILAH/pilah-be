"""Fail-closed Cloud Run and Cloud SQL preflight helpers for PIL-530."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

PROJECT = "pilah-app"
REGION = "asia-southeast2"
SERVICE = "pilah-be"
SQL_INSTANCE_NAME = "pilah-postgres"
INSTANCE = f"{PROJECT}:{REGION}:{SQL_INSTANCE_NAME}"
DATABASE = "pilah"
DB_USER = "pilah"
API_CONFIRMATION = "PIL-530-PRODUCTION-ONLY"
MONITORING_API = "https://monitoring.googleapis.com/v3/projects"
_CLOUD_SQL_RESOURCE = (
    ' AND resource.type="cloudsql_database"'
    f' AND resource.labels.project_id="{PROJECT}"'
    f' AND resource.labels.database_id="{PROJECT}:{SQL_INSTANCE_NAME}"'
    f' AND resource.labels.region="{REGION}"'
)

METRIC_FILTERS = {
    "cloud_run_cpu_utilization": (
        'metric.type="run.googleapis.com/container/cpu/utilizations" '
        'AND resource.type="cloud_run_revision" '
        f'AND resource.labels.service_name="{SERVICE}" '
        f'AND resource.labels.location="{REGION}"'
    ),
    "cloud_run_memory_utilization": (
        'metric.type="run.googleapis.com/container/memory/utilizations" '
        'AND resource.type="cloud_run_revision" '
        f'AND resource.labels.service_name="{SERVICE}" '
        f'AND resource.labels.location="{REGION}"'
    ),
    "cloud_run_instance_count": (
        'metric.type="run.googleapis.com/container/instance_count" '
        'AND resource.type="cloud_run_revision" '
        f'AND resource.labels.service_name="{SERVICE}" '
        f'AND resource.labels.location="{REGION}"'
    ),
    "cloud_run_request_count": (
        'metric.type="run.googleapis.com/request_count" '
        'AND resource.type="cloud_run_revision" '
        f'AND resource.labels.service_name="{SERVICE}" '
        f'AND resource.labels.location="{REGION}"'
    ),
    "cloud_run_request_latency": (
        'metric.type="run.googleapis.com/request_latencies" '
        'AND resource.type="cloud_run_revision" '
        f'AND resource.labels.service_name="{SERVICE}" '
        f'AND resource.labels.location="{REGION}"'
    ),
    "cloud_run_pending_latency": (
        'metric.type="run.googleapis.com/request_latency/pending" '
        'AND resource.type="cloud_run_revision" '
        f'AND resource.labels.service_name="{SERVICE}" '
        f'AND resource.labels.location="{REGION}"'
    ),
    "cloud_run_user_execution_latency": (
        'metric.type="run.googleapis.com/request_latency/user_execution" '
        'AND resource.type="cloud_run_revision" '
        f'AND resource.labels.service_name="{SERVICE}" '
        f'AND resource.labels.location="{REGION}"'
    ),
    "cloud_sql_cpu_utilization": (
        'metric.type="cloudsql.googleapis.com/database/cpu/utilization"' + _CLOUD_SQL_RESOURCE
    ),
    "cloud_sql_memory_utilization": (
        'metric.type="cloudsql.googleapis.com/database/memory/utilization"' + _CLOUD_SQL_RESOURCE
    ),
    "cloud_sql_connections": (
        'metric.type="cloudsql.googleapis.com/database/postgresql/num_backends"'
        + _CLOUD_SQL_RESOURCE
    ),
    "cloud_sql_new_connections": (
        'metric.type="cloudsql.googleapis.com/database/postgresql/new_connection_count"'
        + _CLOUD_SQL_RESOURCE
    ),
    "cloud_sql_waits": (
        'metric.type="cloudsql.googleapis.com/database/postgresql/backends_in_wait"'
        + _CLOUD_SQL_RESOURCE
    ),
}


@dataclass(repr=False)
class ProductionDeployment:
    api_base: str
    revision: str
    image: str
    cloud_sql_instance: str
    db_name: str
    db_user: str
    db_password: str = field(repr=False)

    def evidence(self) -> dict[str, Any]:
        return {
            "project": PROJECT,
            "region": REGION,
            "service": SERVICE,
            "api_base": self.api_base,
            "revision": self.revision,
            "image": self.image,
            "cloud_sql_instance": self.cloud_sql_instance,
            "database": self.db_name,
            "restart_count": "unavailable: Cloud Run service metrics have no restart counter",
        }


def _cloud_sql_instance(template: dict[str, Any]) -> str:
    annotations = (template.get("metadata") or {}).get("annotations", {})
    instance = annotations.get("run.googleapis.com/cloudsql-instances", "")
    return instance if isinstance(instance, str) else ""


def _container_environment(container: dict[str, Any]) -> dict[str, str]:
    values: dict[str, str] = {}
    for entry in container.get("env", []):
        # Secret-backed environment entries are intentionally not resolved here.
        if isinstance(entry.get("value"), str):
            values[entry.get("name", "")] = entry["value"]
    return values


def _service_parts(
    resource: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    if not isinstance(resource, dict):
        raise ValueError("Cloud Run service identity did not match the production allowlist")
    metadata = resource.get("metadata", {}) or {}
    status = resource.get("status", {}) or {}
    template = resource.get("spec", {}).get("template", {}) or {}
    template_spec = template.get("spec", {}) or {}
    containers = template_spec.get("containers", []) or template.get("containers", [])
    service_name = metadata.get("name", "").split("/")[-1]
    if service_name != SERVICE or not containers:
        raise ValueError("Cloud Run service identity did not match the production allowlist")
    return status, template, containers[0]


def _validate_traffic(status: dict[str, Any]) -> str:
    latest = status.get("latestReadyRevisionName", "")
    created = status.get("latestCreatedRevisionName", latest)
    traffic = [row for row in status.get("traffic", []) if row.get("percent", 0)]
    if (
        not isinstance(latest, str)
        or not latest
        or created != latest
        or sum(row.get("percent", 0) for row in traffic) != 100
        or any(
            row.get("revisionName") != latest and not row.get("latestRevision", False)
            for row in traffic
        )
    ):
        raise ValueError("Production traffic is not fully serving the latest ready revision")
    return latest


def _verified_api_base(status: dict[str, Any], requested_base_url: str | None) -> str:
    api_url = status.get("url", "").rstrip("/")
    parsed_url = urlsplit(api_url)
    if (
        parsed_url.scheme != "https"
        or not parsed_url.hostname
        or not parsed_url.hostname.endswith(".run.app")
        or parsed_url.path
        or parsed_url.query
        or parsed_url.fragment
        or parsed_url.username
        or parsed_url.password
    ):
        raise ValueError("Cloud Run service URL is missing or unexpected")
    api_base = f"{api_url}/api/v1"
    if requested_base_url and requested_base_url.rstrip("/") != api_base:
        raise ValueError("Requested API URL does not match the verified production service")
    return api_base


def _validate_database_environment(container: dict[str, Any]) -> tuple[dict[str, str], str]:
    env = _container_environment(container)
    image = container.get("image", "")
    if (
        not image
        or env.get("PILAH_ENVIRONMENT") != "production"
        or env.get("DJANGO_DEBUG", "").lower() != "false"
        or env.get("DB_ENGINE") != "django.db.backends.postgresql"
        or env.get("DB_NAME") != DATABASE
        or env.get("DB_USER") != DB_USER
        or not env.get("DB_PASSWORD")
        or env.get("DB_HOST") != f"/cloudsql/{INSTANCE}"
        or env.get("DB_PORT") != "5432"
    ):
        raise ValueError("Production database settings did not match the expected target")
    return env, image


def validate_service(
    resource: dict[str, Any], requested_base_url: str | None = None
) -> ProductionDeployment:
    status, template, container = _service_parts(resource)
    latest = _validate_traffic(status)
    cloud_sql_instance = _cloud_sql_instance(template)
    if cloud_sql_instance != INSTANCE:
        raise ValueError("Cloud Run SQL connection did not match the production allowlist")
    api_base = _verified_api_base(status, requested_base_url)
    env, image = _validate_database_environment(container)

    return ProductionDeployment(
        api_base=api_base,
        revision=latest,
        image=image,
        cloud_sql_instance=cloud_sql_instance,
        db_name=env["DB_NAME"],
        db_user=env["DB_USER"],
        db_password=env["DB_PASSWORD"],
    )


def _private_socket_root(path: Path) -> bool:
    try:
        resolved = path.resolve(strict=True)
        root_stat = resolved.stat()
        temp_root = Path(tempfile.gettempdir()).resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    return (
        path == resolved
        and resolved.parent == temp_root
        and resolved.name.startswith("pil530-cloud-sql-")
        and stat.S_ISDIR(root_stat.st_mode)
        and stat.S_IMODE(root_stat.st_mode) == 0o700
        and root_stat.st_uid == os.getuid()
    )


def describe_production_service(requested_base_url: str | None = None) -> ProductionDeployment:
    command = [
        "gcloud",
        "run",
        "services",
        "describe",
        SERVICE,
        f"--project={PROJECT}",
        f"--region={REGION}",
        "--format=json",
        "--quiet",
        "--verbosity=error",
    ]
    try:
        result = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
            shell=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("Could not inspect the allowlisted Cloud Run service") from None
    if result.returncode:
        raise RuntimeError("Cloud Run preflight failed; diagnostic output was suppressed")
    try:
        resource = json.loads(result.stdout)
        return validate_service(resource, requested_base_url)
    except (TypeError, KeyError, ValueError) as error:
        if isinstance(error, ValueError) and str(error).startswith(
            (
                "Cloud Run service identity",
                "Production traffic",
                "Cloud Run SQL connection",
                "Cloud Run service URL",
                "Requested API URL",
                "Production database settings",
            )
        ):
            raise
        raise RuntimeError("Cloud Run preflight response was invalid") from None


@contextmanager
def production_database_environment(deployment: ProductionDeployment) -> Iterator[dict[str, str]]:
    try:
        directory = tempfile.TemporaryDirectory(prefix="pil530-cloud-sql-")
    except OSError:
        raise RuntimeError("Could not create a private Cloud SQL socket directory") from None

    with directory as root_value:
        socket_root = Path(root_value)
        if not _private_socket_root(socket_root):
            raise RuntimeError("Cloud SQL socket directory was not private")
        socket_host = str(socket_root / INSTANCE)
        proxy: subprocess.Popen[bytes] | None = None
        try:
            try:
                proxy = subprocess.Popen(
                    ["cloud-sql-proxy", "--unix-socket", str(socket_root), INSTANCE],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    shell=False,
                )
            except OSError:
                raise RuntimeError(
                    "cloud-sql-proxy is unavailable; no production DB was contacted"
                ) from None

            socket_path = Path(socket_host)
            for _ in range(40):
                if proxy.poll() is not None:
                    raise RuntimeError("Cloud SQL proxy exited before creating its socket")
                if socket_path.exists():
                    break
                time.sleep(0.25)
            else:
                raise RuntimeError("Cloud SQL proxy did not open the allowlisted socket")

            environment = {
                key: os.environ[key]
                for key in (
                    "PATH",
                    "HOME",
                    "USER",
                    "TMPDIR",
                    "TEMP",
                    "LANG",
                    "LC_ALL",
                    "LD_LIBRARY_PATH",
                    "VIRTUAL_ENV",
                )
                if key in os.environ
            }
            environment.update(
                {
                    "DJANGO_SETTINGS_MODULE": "config.settings",
                    "DJANGO_DEBUG": "false",
                    "DJANGO_SECRET_KEY": "pil530-local-management-command-only",
                    "PILAH_ENVIRONMENT": "production",
                    "DB_ENGINE": "django.db.backends.postgresql",
                    "DB_NAME": deployment.db_name,
                    "DB_USER": deployment.db_user,
                    "DB_PASSWORD": deployment.db_password,
                    "DB_HOST": socket_host,
                    "DB_PORT": "5432",
                    "DB_CONN_MAX_AGE": "0",
                    "PILAH_LOAD_TEST_DB_INSTANCE": INSTANCE,
                    "PILAH_LOAD_TEST_DB_HOST": socket_host,
                    "PILAH_LOAD_TEST_SOCKET_ROOT": str(socket_root),
                    "GS_BUCKET_NAME": "",
                    "PYTHON_DOTENV_DISABLED": "1",
                }
            )
            yield environment
        finally:
            _stop_proxy(proxy)


def _stop_proxy(proxy: subprocess.Popen[bytes] | None) -> None:
    if proxy is None:
        return
    proxy.terminate()
    try:
        proxy.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proxy.kill()
        proxy.wait(timeout=10)


def _read_metric_page(
    token: str, filter_text: str, start: str, end: str, page_token: str | None = None
) -> dict[str, Any]:
    parameters = {
        "filter": filter_text,
        "interval.startTime": start,
        "interval.endTime": end,
        "view": "FULL",
        "pageSize": "1000",
    }
    if page_token:
        parameters["pageToken"] = page_token
    url = f"{MONITORING_API}/{PROJECT}/timeSeries?{urllib.parse.urlencode(parameters)}"
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.load(response)
    if not isinstance(payload, dict):
        raise RuntimeError("Cloud Monitoring returned an invalid metrics response")
    return payload


def _clean_series(series: dict[str, Any]) -> dict[str, Any]:
    return {
        "metric_labels": series.get("metric", {}).get("labels", {}),
        "resource_labels": series.get("resource", {}).get("labels", {}),
        "points": [
            {
                "start_time": point.get("interval", {}).get("startTime"),
                "end_time": point.get("interval", {}).get("endTime"),
                "value": point.get("value"),
            }
            for point in series.get("points", [])
        ],
    }


def _metric_filter_for_revision(name: str, filter_text: str, revision: str | None) -> str:
    if name.startswith("cloud_run_") and revision is not None:
        return filter_text + f' AND resource.labels.revision_name="{revision}"'
    return filter_text


def collect_metrics(
    start_time: datetime, end_time: datetime | None = None, revision: str | None = None
) -> dict[str, Any]:
    if revision is not None and not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", revision):
        raise ValueError("Cloud Run revision name is invalid")
    end_time = end_time or datetime.now(timezone.utc)
    interval_start = start_time.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    interval_end = end_time.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    result: dict[str, Any] = {
        "interval_start": interval_start,
        "interval_end": interval_end,
        "cloud_run_restart_count": "unavailable: no Cloud Run service restart metric",
        "metrics": {},
    }
    try:
        token_result = subprocess.run(
            ["gcloud", "auth", "print-access-token", f"--project={PROJECT}", "--quiet"],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
            shell=False,
        )
        if token_result.returncode:
            raise RuntimeError
        token = token_result.stdout.strip()
        if not token:
            raise RuntimeError
    except (OSError, subprocess.SubprocessError, RuntimeError):
        result["status"] = "unavailable: could not obtain Cloud Monitoring credentials"
        return result

    for name, filter_text in METRIC_FILTERS.items():
        filter_text = _metric_filter_for_revision(name, filter_text, revision)
        try:
            page = _read_metric_page(token, filter_text, interval_start, interval_end)
            series = page.get("timeSeries", [])
            next_page = page.get("nextPageToken")
            while next_page:
                page = _read_metric_page(
                    token, filter_text, interval_start, interval_end, next_page
                )
                series.extend(page.get("timeSeries", []))
                next_page = page.get("nextPageToken")
            result["metrics"][name] = {
                "status": "sampled" if series else "no samples returned",
                "series": [_clean_series(row) for row in series],
            }
        except (OSError, subprocess.SubprocessError, ValueError):
            result["metrics"][name] = {"status": "unavailable", "series": []}
    result["status"] = "collected"
    return result


def recent_metrics(minutes: int = 5) -> dict[str, Any]:
    return collect_metrics(datetime.now(timezone.utc) - timedelta(minutes=minutes))
