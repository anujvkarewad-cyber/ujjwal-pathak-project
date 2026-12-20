# Deployment policy

## Current source of truth

This repository (`ujjwal-pathak-project`) deploys the **mentor dashboard and backend to Google Cloud Run** through the `deploy-cloud-run` GitHub Actions workflow in `.github/workflows/deploy-cloud-run.yml`. The workflow runs on pushes to `main`, including after a PR merge, and performs the deployment and live health checks.

**This project has no Vercel connection. Do not use, configure, recommend, or bring Vercel into deployment instructions or deployment troubleshooting for this project.** Treat the Cloud Run workflow above as the only deployment path for this repository.

## Student dashboard and OTA are separate

The student web app and Android OTA are maintained in the separate repository `anujvkarewad-cyber/student-dashboard-frontend`. Its `Tested student web and OTA release` workflow is the release path for that app. It can deploy the student web app to Cloud Run and publish compatible JS/assets through EAS OTA; it does not publish an APK.

For an intentional manual OTA-only release on `main` when CI is red, the workflow inputs are:

- `confirm=release-with-red-ci`
- `skip_web_deploy=skip-web`

The workflow also has repository-variable and release-environment gates; a dispatch alone does not guarantee a release.

## GitHub Actions dispatch permission troubleshooting

If `gh workflow run` or an Actions repository-variable API request returns **HTTP 403 `Resource not accessible by integration`**, the GitHub credential used in Arena can read repository/workflow metadata but lacks the relevant Actions permission. Workflow dispatch requires Actions write access; reading Actions variables requires Actions read access. Reconnect GitHub in Arena with Actions read/write access, then retry. Do not request, paste, or store credentials in chat, and do not try to bypass the permission boundary with another credential.

## Local development

```sh
./run-backend.sh    # FastAPI on :8010
./run-frontend.sh   # Mentor SPA on :3000; /api proxied to :8010
```
