# Backend monitoring with Sentry

The Django settings initialize Sentry only when `SENTRY_DSN` is nonempty.
Errors, standard Python logs at INFO and above, and Django request/database
traces go to the `pilah/pilah-backend` Sentry project. ERROR logs also create
error events. Request bodies, cookies, request headers, URL query values,
user details, local variables and database parameter values are excluded.
Avoid personal data and credentials in log messages and exception text.

## Local development

Install `requirements.txt`, then set these in your ignored `.env`:

```dotenv
SENTRY_DSN=<DSN from Sentry project settings>
SENTRY_ENVIRONMENT=development
SENTRY_RELEASE=<commit SHA>
SENTRY_TRACES_SAMPLE_RATE=1.0
```

Run `python manage.py runserver`. Review Issues, Traces and Logs in Sentry.
An empty DSN disables collection; keep it empty for automated tests.

## Production deployment

The GitHub Cloud Run workflow reads repository variables `SENTRY_DSN` and
optionally `SENTRY_TRACES_SAMPLE_RATE` (default 0.1). It supplies the commit SHA
as the release and sets the environment to `production`. Add the DSN variable
before the approved deployment. No Sentry auth token is needed for runtime
error reporting. Python source frames do not require JavaScript source maps.

The manual deployment script accepts the same variables and `SENTRY_RELEASE`;
set the latter to the deployed commit SHA (its fallback is `manual`). Existing
production deployment uses `--set-env-vars`, so monitoring variables must be
included in the deployment configuration to survive later redeployments.

This change prepares deployment configuration; it does not deploy the service.
After deployment, verify production errors, logs and traces in the dashboard.
Local verification alone does not establish production monitoring.

## Verification evidence

A temporary route in the real Django app raised
`RuntimeError: PILAH Sentry setup verification 2026-12-09`.
Sentry received issue [PILAH-BACKEND-1](https://pilah.sentry.io/issues/166677401/),
a request trace and logs. The issue's application frame showed the source line.
The temporary route was removed after verification. This was development data.

The first attempted RED run was blocked by missing DRF and was not a valid RED.
A corrected standalone test then failed because `config.monitoring` was absent.
After implementation it passed. A second RED exposed missing collection
controls for query values/local variables; its GREEN passed the focused suite.
The production deployment regression initially failed for both deployment paths.
Tests for disabled collection and development sampling were added afterward as
regressions, not claimed as demonstrated RED cycles.
