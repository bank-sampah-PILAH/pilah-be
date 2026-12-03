"""Run PIL-393 locally, on Fly staging, or through PIL-530's guarded opt-in."""

import argparse
import hashlib
import json
import os
import platform
import re
import shlex
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

LOAD_DIR = Path(__file__).resolve().parent
REPO_ROOT = LOAD_DIR.parent.parent
if str(LOAD_DIR) not in sys.path:
    sys.path.insert(0, str(LOAD_DIR))

from production import (  # noqa: E402
    API_CONFIRMATION as PRODUCTION_CONFIRMATION,
)
from production import (  # noqa: E402
    INSTANCE as PRODUCTION_INSTANCE,
)
from production import (  # noqa: E402
    ProductionDeployment,
    collect_metrics,
    describe_production_service,
    production_database_environment,
)

STAGING = "https://pilah-be-staging.fly.dev/api/v1"
APP = "pilah-be-staging"
CONFIRMATION = "PIL-393-STAGING-ONLY"
FIXTURE_ACTIONS = {"seed": "seed", "reset": "reset", "audit": "audit", "cleanup": "cleanup"}
K6_ENVIRONMENT_KEYS = (
    "PATH",
    "HOME",
    "TMPDIR",
    "TEMP",
    "LANG",
    "LC_ALL",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
)


def target_url(value: str) -> str:
    value = value.rstrip("/")
    if value != STAGING and not re.fullmatch(
        r"http://(?:127\.0\.0\.1|localhost):\d+/api/v1",  # NOSONAR(S5332)
        value,
    ):
        raise ValueError("Only the exact Fly staging API or loopback API is allowed")
    return value


def validate_run_id(value: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", value):
        raise ValueError("run-id must be 1–32 lowercase letters, digits or hyphens")
    return value


def private_write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Paths are selected by the local operator; O_NOFOLLOW protects the final target.
    descriptor = os.open(  # NOSONAR(S8707)
        path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600
    )
    os.fchmod(descriptor, 0o600)
    with os.fdopen(descriptor, "w") as output:
        json.dump(data, output, indent=2)


def sanitize_fixture_result(data: Any, run_id: str, action: str) -> dict[str, Any]:
    if not isinstance(data, dict) or data.get("run_id") != run_id:
        raise RuntimeError(f"Fixture {action} returned a mismatched run ID")
    allowed_fields = {
        "run_id",
        "customers",
        "history",
        "fixture_profile",
        "new_writes",
        "payout_drafts",
        "payouts",
        "integrity_errors",
        "cleaned",
        "retained_immutable_prices",
        "archived_bank_id",
        "connections",
        "active",
        "waiting_for_lock",
        "database_metrics",
    }
    return {key: value for key, value in data.items() if key in allowed_fields}


def authenticate(
    path: Path,
    base: str,
    interval: float = 16,
    deployment: ProductionDeployment | None = None,
) -> None:
    if deployment is not None:
        if base != deployment.api_base:
            raise ValueError("Login target does not match the verified production service")
    else:
        base = target_url(base)
    # The operator supplies a private local credential manifest.
    manifest = json.loads(path.read_text())  # NOSONAR(S8707)
    for index, account in enumerate(manifest["accounts"]):
        if account.get("access_token"):
            continue
        if index:
            time.sleep(interval)
        payload = json.dumps({"email": account["email"], "password": account["password"]}).encode()
        request = urllib.request.Request(
            base + "/auth/login", data=payload, headers={"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                session = json.load(response)
        except urllib.error.HTTPError as error:
            raise RuntimeError(
                f"Account {index}: login HTTP {error.code}; do not bypass throttling"
            ) from None
        user = session["user"]
        if (
            user["id"] != account["id"]
            or user["role"] != account["role"]
            or user["bank_sampah_id"] != manifest["bank_id"]
        ):
            raise RuntimeError(f"Account {index}: login identity mismatch")
        account["access_token"] = session["access_token"]
        private_write(path, manifest)
        print(f"Authenticated account {index + 1}/{len(manifest['accounts'])}", flush=True)


def fixture(
    args: argparse.Namespace,
    action: str,
    expected: int | None = None,
    *,
    expected_drafts: int | None = None,
    expected_payouts: int | None = None,
) -> dict[str, Any]:
    run_id = validate_run_id(args.run_id)
    try:
        action = FIXTURE_ACTIONS[action]
    except KeyError:
        raise ValueError("Unsupported fixture action") from None

    production = getattr(args, "production", False)
    deployment: ProductionDeployment | None = getattr(args, "_production_deployment", None)
    if production:
        if deployment is None:
            raise RuntimeError("Production fixture access requires a completed preflight")
        base_url = deployment.api_base
    else:
        deployment = None
        base_url = target_url(args.base_url)

    if action == "seed" and base_url == STAGING:
        raise ValueError("Fixture seeding through Fly staging is not supported by this runner")
    if base_url == STAGING:
        _check_staging_health()

    command = _fixture_command(
        args,
        action,
        run_id,
        production,
        expected,
        expected_drafts,
        expected_payouts,
    )
    result = _execute_fixture_command(command, base_url, deployment)
    if result.returncode:
        _raise_fixture_failure(result, production, action)
    return _parse_fixture_result(result.stdout, run_id, action)


def _check_staging_health() -> None:
    with urllib.request.urlopen(STAGING.removesuffix("/api/v1") + "/healthz", timeout=45) as health:
        if health.status != 200:
            raise RuntimeError("Staging health check failed before fixture access")


def _fixture_command(
    args: argparse.Namespace,
    action: str,
    run_id: str,
    production: bool,
    expected: int | None,
    expected_drafts: int | None,
    expected_payouts: int | None,
) -> list[str]:
    command = [
        "python",
        "manage.py",
        "load_test_data",
        action,
        "--run-id",
        run_id,
        "--confirm",
        PRODUCTION_CONFIRMATION if production else CONFIRMATION,
        "--profile",
        getattr(args, "profile", "full"),
    ]
    if action == "seed":
        command += ["--manifest", str(args.accounts.resolve())]
    if production:
        command += ["--production-instance", PRODUCTION_INSTANCE]
    if expected is not None:
        command += ["--expected-writes", str(expected)]
    if expected_drafts is not None:
        command += ["--expected-drafts", str(expected_drafts)]
    if expected_payouts is not None:
        command += ["--expected-payouts", str(expected_payouts)]
    return command


def _staging_fixture_command(command: list[str]) -> list[str]:
    source = (
        "import os,sys; sys.path.insert(0, '/app'); "
        "os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings'); "
        "import django; django.setup()\n"
        + Path(__file__)
        .resolve()
        .parents[2]
        .joinpath("api/management/commands/load_test_data.py")
        .read_text()
        + "\nCommand().run_from_argv(sys.argv)\n"
    )
    return [
        "flyctl",
        "ssh",
        "console",
        "--app",
        APP,
        "-C",
        shlex.join(["python", "-c", source, *command[2:]]),
    ]


def _execute_fixture_command(
    command: list[str],
    base_url: str,
    deployment: ProductionDeployment | None,
) -> subprocess.CompletedProcess[str]:
    if base_url == STAGING:
        return subprocess.run(
            _staging_fixture_command(command),
            check=False,
            capture_output=True,
            text=True,
            timeout=180,
            shell=False,
        )
    if deployment is not None:
        command[0] = sys.executable
        command[1] = str(REPO_ROOT / "manage.py")
        with production_database_environment(deployment) as production_environment:
            return subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
                timeout=180,
                shell=False,
                cwd=REPO_ROOT,
                env=production_environment,
            )
    command[0] = sys.executable
    # CLI values are regex-restricted/allowlisted; execution uses a shell-free argv.
    return subprocess.run(  # NOSONAR(S8705)
        command, check=False, capture_output=True, text=True, timeout=180, shell=False
    )


def _raise_fixture_failure(
    result: subprocess.CompletedProcess[str], production: bool, action: str
) -> None:
    message = (result.stderr or result.stdout).strip().splitlines()
    if production:
        raise RuntimeError(f"Production fixture {action} failed; database diagnostics suppressed")
    raise RuntimeError(f"Fixture {action} failed: {message[-1] if message else 'no diagnostic'}")


def _parse_fixture_result(stdout: str, run_id: str, action: str) -> dict[str, Any]:
    # Fly's connection banner can precede JSON; accept only expected audit fields.
    try:
        data = json.loads(
            next(line for line in reversed(stdout.splitlines()) if line.startswith("{"))
        )
    except (StopIteration, json.JSONDecodeError):
        raise RuntimeError(f"Fixture {action} returned no valid audit result") from None
    return sanitize_fixture_result(data, run_id, action)


def snapshot(
    output: Path,
    args: argparse.Namespace | None = None,
    metrics_start: datetime | None = None,
) -> None:
    data: dict[str, Any] = {
        "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "runner": platform.platform(),
        "cpu_count": os.cpu_count(),
        "runner_load_average": os.getloadavg(),
        "runner_revision": None,
        "deployed_source_revision": None,
        "deployed_source_revision_status": (
            "unavailable: Fly machine metadata does not identify the deployed source revision"
        ),
    }
    deployment: ProductionDeployment | None = (
        getattr(args, "_production_deployment", None) if args is not None else None
    )
    try:
        data["runner_revision"] = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True
        ).strip()
        data["runner_source_sha256"] = {
            str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in [
                Path("api/management/commands/load_test_data.py"),
                *Path("tests/load").glob("*.py"),
                Path("tests/load/journeys.js"),
            ]
        }
        data["runner_working_diff_sha256"] = hashlib.sha256(
            subprocess.check_output(["git", "diff", "HEAD"])
        ).hexdigest()
    except (OSError, subprocess.SubprocessError) as error:
        data["runner_metadata_unavailable"] = type(error).__name__
    if args is not None and getattr(args, "production", False):
        if deployment is None:
            raise RuntimeError("Production snapshot requires a completed preflight")
        data["production_deployment"] = deployment.evidence()
        data["cloud_metrics"] = collect_metrics(
            metrics_start or datetime.now(timezone.utc) - timedelta(minutes=5),
            revision=deployment.revision,
        )
        private_write(output, data)
        return
    try:
        machines = json.loads(
            subprocess.check_output(
                ["flyctl", "machine", "list", "--app", APP, "--json"], text=True, timeout=60
            )
        )
        data["machines"] = [
            {
                "id": m["id"],
                "state": m["state"],
                "region": m["region"],
                "guest": m["config"].get("guest"),
                "image": m["config"].get("image"),
                "events": m.get("events", []),
            }
            for m in machines
        ]
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        data["snapshot_unavailable"] = type(error).__name__
    private_write(output, data)


def run_trial(
    args: argparse.Namespace,
    mode: str,
    users: int,
    label: str,
    contention: str = "separate",
    smoke_role: str = "pengelola",
) -> bool:
    # The runner writes artifacts to the operator-selected output directory.
    args.output.mkdir(  # NOSONAR(S8707)
        parents=True, exist_ok=True, mode=0o700
    )
    folder = args.output / label
    folder.mkdir(mode=0o700)
    production = getattr(args, "production", False)
    if production:
        current = describe_production_service(args.base_url)
        original: ProductionDeployment = args._production_deployment
        if (current.api_base, current.revision, current.image) != (
            original.api_base,
            original.revision,
            original.image,
        ):
            raise RuntimeError("Production deployment changed during the planned test run")
    trial_started = datetime.now(timezone.utc)
    fixture(args, "reset")
    snapshot(folder / "before.json", args, trial_started - timedelta(minutes=5))
    summary = folder / "summary.json"
    environment = {key: os.environ[key] for key in K6_ENVIRONMENT_KEYS if key in os.environ}
    environment.update(
        {
            "BASE_URL": args.base_url,
            "ACCOUNTS": str(args.accounts.resolve()),
            "USERS": str(users),
            "MODE": mode,
            "TRIAL_ID": label,
            "SUMMARY": str(summary.resolve()),
            "CONTENTION": contention,
            "SMOKE_ROLE": smoke_role,
            "PROBE_ROLE": getattr(args, "probe_role", None) or "",
        }
    )
    if production:
        environment.update(
            {
                "PRODUCTION": "1",
                "PRODUCTION_CONFIRMATION": PRODUCTION_CONFIRMATION,
                "PRODUCTION_API_URL": args.base_url,
            }
        )
    telemetry_file = (folder / "telemetry.jsonl").open("w")
    monitor = None
    try:
        if args.base_url == STAGING:
            monitor_path = Path(__file__).with_name("monitor.py")
            monitor_source = monitor_path.read_text()
            # This checked-in source is shell-quoted before Fly receives it.
            monitor = subprocess.Popen(
                [
                    "flyctl",
                    "ssh",
                    "console",
                    "--app",
                    APP,
                    "-C",
                    shlex.join(["python", "-u", "-c", monitor_source]),  # NOSONAR(S6350)
                ],
                stdout=telemetry_file,
                stderr=subprocess.DEVNULL,
                shell=False,
            )
        result = subprocess.run(
            [
                "k6",
                "run",
                "--quiet",
                "--out",
                f"json={folder.resolve() / 'samples.json'}",
                str(Path(__file__).with_name("journeys.js")),
            ],
            env=environment,
            check=False,
            shell=False,
        )
    finally:
        try:
            if monitor:
                try:
                    monitor.send_signal(signal.SIGINT)
                finally:
                    try:
                        monitor.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        monitor.terminate()
                        monitor.wait(timeout=10)
        finally:
            telemetry_file.close()
    metrics = json.loads(summary.read_text())["metrics"] if summary.exists() else {}
    expected = int(metrics.get("new_writes", {}).get("values", {}).get("count", 0)) + getattr(
        args, "probe_writes", 0
    )
    expected_drafts = int(metrics.get("payout_drafts", {}).get("values", {}).get("count", 0))
    expected_payouts = int(metrics.get("payout_writes", {}).get("values", {}).get("count", 0))
    audit = fixture(
        args,
        "audit",
        expected,
        expected_drafts=expected_drafts,
        expected_payouts=expected_payouts,
    )
    private_write(folder / "audit.json", audit)
    snapshot(folder / "after.json", args, trial_started)
    passed = result.returncode == 0 and audit["integrity_errors"] == 0
    private_write(
        folder / "result.json",
        {
            "trial": label,
            "mode": mode,
            "users": users,
            "contention": contention,
            "probe_role": getattr(args, "probe_role", None),
            "k6_exit_code": result.returncode,
            "passed": passed,
            "expected_new_writes": expected,
            "telemetry": (
                "Cloud Monitoring time series are in before.json and after.json; "
                "Cloud Run restart counts are unavailable"
                if production
                else "telemetry.jsonl contains guest CPU/memory and sampled DB connections/lock waits; empty data means unavailable"
            ),
        },
    )
    return passed


def _parse_args() -> tuple[argparse.ArgumentParser, argparse.Namespace]:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=(
            "seed",
            "auth",
            "smoke",
            "matrix",
            "burst",
            "probe",
            "snapshot",
            "audit",
            "cleanup",
        ),
    )
    parser.add_argument("--base-url")
    parser.add_argument("--accounts", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--profile", choices=("full", "minimal"), default="full")
    parser.add_argument("--production", action="store_true")
    parser.add_argument("--confirm-production", default="")
    parser.add_argument("--users", type=int, choices=(10, 20, 30))
    parser.add_argument("--probe-role", choices=("pengelola", "nasabah"))
    parser.add_argument("--probe-writes", type=int, default=0)
    return parser, parser.parse_args()


def _validate_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    try:
        validate_run_id(args.run_id)
    except ValueError as error:
        parser.error(str(error))

    if args.production:
        _validate_production_args(parser, args)
    else:
        _validate_staging_args(parser, args)

    _validate_manifest_args(parser, args)
    _validate_probe_args(parser, args)


def _validate_production_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.confirm_production != PRODUCTION_CONFIRMATION:
        parser.error(f"Production requires --confirm-production={PRODUCTION_CONFIRMATION}")
    if args.profile != "minimal":
        parser.error("Production tests require --profile=minimal")


def _validate_staging_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.confirm_production:
        parser.error("--confirm-production requires --production")
    try:
        args.base_url = target_url(args.base_url or STAGING)
    except ValueError as error:
        parser.error(str(error))


def _validate_manifest_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.action == "seed":
        if args.accounts.exists():
            parser.error("seed requires a new accounts manifest path")
        if not args.accounts.is_absolute():
            parser.error("seed requires an absolute accounts manifest path")
    else:
        try:
            manifest = json.loads(args.accounts.read_text())
        except (OSError, json.JSONDecodeError):
            parser.error("accounts manifest could not be read")
        if args.run_id != manifest.get("run_id"):
            parser.error("run-id must match the account manifest")
        if manifest.get("fixture_profile", "full") != args.profile:
            parser.error("fixture profile must match the account manifest")


def _validate_probe_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.action == "probe" and (args.probe_role is None or args.users is None):
        parser.error("probe requires --users and --probe-role")
    if args.probe_writes < 0 or (args.probe_writes and args.action != "probe"):
        parser.error("Only probe runs may declare non-negative actual-client writes")
    if args.probe_role and args.action != "probe":
        parser.error("Only probe runs may reserve one virtual-user slot")


def _run_single_action(args: argparse.Namespace) -> bool:
    if args.action in ("seed", "audit", "cleanup"):
        print(json.dumps(fixture(args, args.action)))
    elif args.action == "auth":
        authenticate(
            args.accounts,
            args.base_url,
            deployment=getattr(args, "_production_deployment", None),
        )
    elif args.action == "snapshot":
        snapshot(args.output / "deployment.json", args)
    else:
        return False
    return True


def _build_trials(args: argparse.Namespace) -> list[tuple[str, int, str, str, str]]:
    if args.action == "smoke":
        trials = [
            ("smoke", 1, f"baseline-{role}", "separate", role) for role in ("pengelola", "nasabah")
        ]
    elif args.action == "probe":
        assert args.users is not None and args.probe_role is not None
        trials = [
            (
                "realistic",
                args.users,
                f"probe-{args.users}-{args.probe_role}",
                "separate",
                "pengelola",
            )
        ]
    elif args.action == "matrix":
        levels = [args.users] if args.users is not None else [10, 20, 30]
        trials = [
            ("realistic", users, f"realistic-{users}-{repeat}", "separate", "pengelola")
            for users in levels
            for repeat in (1, 2, 3)
        ]
    else:
        levels = [args.users] if args.users is not None else [10, 20, 30]
        trials = [
            ("burst", users, f"burst-{users}-{contention}-{repeat}", contention, "pengelola")
            for users in levels
            for contention in ("separate", "shared")
            for repeat in (1, 2, 3)
        ]

    return trials


def _run_trials(args: argparse.Namespace, trials: list[tuple[str, int, str, str, str]]) -> None:
    failed_level = None
    for mode, users, label, contention, role in trials:
        if failed_level is not None and users != failed_level:
            raise SystemExit(f"Stopped before escalating beyond {failed_level} users")
        if not run_trial(args, mode, users, label, contention, role):
            result = json.loads((args.output / label / "result.json").read_text())
            if mode == "burst" and result["k6_exit_code"] == 99:
                # Finish both cases/repeats at this level; never escalate a failed level.
                failed_level = users
            else:
                raise SystemExit(f"Stopped after failing {label}; investigate before escalation")
    if failed_level is not None:
        raise SystemExit(
            f"Burst latency failed at {failed_level} users; integrity results retained"
        )


def main() -> None:
    parser, args = _parse_args()
    _validate_args(parser, args)
    if args.production:
        try:
            args._production_deployment = describe_production_service(args.base_url)
        except (OSError, RuntimeError, ValueError) as error:
            parser.error(str(error))
        args.base_url = args._production_deployment.api_base
    if _run_single_action(args):
        return
    _run_trials(args, _build_trials(args))


if __name__ == "__main__":
    main()
