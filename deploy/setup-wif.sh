#!/usr/bin/env bash
set -euo pipefail

# One-time keyless Workload Identity Federation + Cloud Run bootstrap.
# Run in Google Cloud Shell (https://shell.cloud.google.com) or locally with gcloud.

PROJECT_ID="${GCP_PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || true)}"
REGION="${REGION:-asia-southeast1}"
GITHUB_REPO="${GITHUB_REPO:-csc-arena/csc-play}"
ARTIFACT_REPO="${ARTIFACT_REPO:-csc-play}"
POOL_ID="${POOL_ID:-github-actions}"
PROVIDER_ID="${PROVIDER_ID:-github}"
DEPLOY_SA_NAME="${DEPLOY_SA_NAME:-csc-play-deployer}"
SECRET_NAME="${SECRET_NAME:-csc-play-database-url}"

: "${PROJECT_ID:?Set GCP_PROJECT_ID or run 'gcloud config set project YOUR_PROJECT_ID'}"
: "${GCS_LEXICON_BUCKET:?Set GCS_LEXICON_BUCKET to your private GCS bucket containing csw24.txt}"

PROJECT_NUMBER=$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')
DEPLOY_SA_EMAIL="${DEPLOY_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
RUNTIME_SA_EMAIL="${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"

echo "==> Enabling required GCP APIs..."
gcloud services enable \
  run.googleapis.com \
  artifactregistry.googleapis.com \
  iam.googleapis.com \
  iamcredentials.googleapis.com \
  secretmanager.googleapis.com \
  storage.googleapis.com \
  --project "$PROJECT_ID"

echo "==> Ensuring Artifact Registry repository '${ARTIFACT_REPO}' exists..."
gcloud artifacts repositories describe "$ARTIFACT_REPO" \
  --location="$REGION" --project="$PROJECT_ID" >/dev/null 2>&1 || \
gcloud artifacts repositories create "$ARTIFACT_REPO" \
  --repository-format=docker \
  --location="$REGION" \
  --description="csc-play container images" \
  --project="$PROJECT_ID"

echo "==> Ensuring deployer service account '${DEPLOY_SA_EMAIL}' exists..."
gcloud iam service-accounts describe "$DEPLOY_SA_EMAIL" \
  --project="$PROJECT_ID" >/dev/null 2>&1 || \
gcloud iam service-accounts create "$DEPLOY_SA_NAME" \
  --display-name="GitHub Actions Cloud Run deployer (csc-play)" \
  --project="$PROJECT_ID"

echo "==> Granting deployer roles..."
for role in roles/run.admin roles/artifactregistry.writer roles/iam.serviceAccountUser; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:${DEPLOY_SA_EMAIL}" \
    --role="$role" \
    --quiet >/dev/null
done

echo "==> Ensuring Workload Identity Pool & GitHub OIDC Provider exist..."
gcloud iam workload-identity-pools describe "$POOL_ID" \
  --location=global --project="$PROJECT_ID" >/dev/null 2>&1 || \
gcloud iam workload-identity-pools create "$POOL_ID" \
  --location=global \
  --display-name="GitHub Actions" \
  --project="$PROJECT_ID"

gcloud iam workload-identity-pools providers describe "$PROVIDER_ID" \
  --workload-identity-pool="$POOL_ID" \
  --location=global --project="$PROJECT_ID" >/dev/null 2>&1 || \
gcloud iam workload-identity-pools providers create-oidc "$PROVIDER_ID" \
  --workload-identity-pool="$POOL_ID" \
  --location=global \
  --issuer-uri="https://token.actions.githubusercontent.com" \
  --attribute-mapping="google.subject=assertion.sub,attribute.actor=assertion.actor,attribute.repository=assertion.repository" \
  --attribute-condition="assertion.repository == '${GITHUB_REPO}'" \
  --project="$PROJECT_ID"

echo "==> Allowing '${GITHUB_REPO}' to impersonate '${DEPLOY_SA_EMAIL}'..."
gcloud iam service-accounts add-iam-policy-binding "$DEPLOY_SA_EMAIL" \
  --role="roles/iam.workloadIdentityUser" \
  --member="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL_ID}/attribute.repository/${GITHUB_REPO}" \
  --project="$PROJECT_ID" \
  --quiet >/dev/null

echo "==> Granting Cloud Run runtime service account read access to bucket '${GCS_LEXICON_BUCKET}'..."
gcloud storage buckets add-iam-policy-binding "gs://${GCS_LEXICON_BUCKET}" \
  --member="serviceAccount:${RUNTIME_SA_EMAIL}" \
  --role="roles/storage.objectViewer" \
  --quiet >/dev/null

if [[ -n "${NEON_DATABASE_URL:-}" ]]; then
  echo "==> Storing NEON_DATABASE_URL in Secret Manager ('${SECRET_NAME}')..."
  gcloud secrets describe "$SECRET_NAME" --project="$PROJECT_ID" >/dev/null 2>&1 || \
    gcloud secrets create "$SECRET_NAME" --replication-policy=automatic --project="$PROJECT_ID"
  printf '%s' "$NEON_DATABASE_URL" | \
    gcloud secrets versions add "$SECRET_NAME" --data-file=- --project="$PROJECT_ID" >/dev/null
fi

if gcloud secrets describe "$SECRET_NAME" --project="$PROJECT_ID" >/dev/null 2>&1; then
  echo "==> Granting Cloud Run runtime service account access to secret '${SECRET_NAME}'..."
  gcloud secrets add-iam-policy-binding "$SECRET_NAME" \
    --member="serviceAccount:${RUNTIME_SA_EMAIL}" \
    --role="roles/secretmanager.secretAccessor" \
    --project="$PROJECT_ID" \
    --quiet >/dev/null
fi

WIF_PROVIDER="projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL_ID}/providers/${PROVIDER_ID}"

cat <<EOF

Done! Add these repository secrets in GitHub:
https://github.com/${GITHUB_REPO}/settings/secrets/actions

  GCP_PROJECT_ID                  = ${PROJECT_ID}
  GCP_WORKLOAD_IDENTITY_PROVIDER  = ${WIF_PROVIDER}
  GCP_SERVICE_ACCOUNT             = ${DEPLOY_SA_EMAIL}
  GCS_LEXICON_BUCKET              = ${GCS_LEXICON_BUCKET}

(Optional: GCP_ARTIFACT_REPO defaults to '${ARTIFACT_REPO}', GCP_DATABASE_URL_SECRET defaults to '${SECRET_NAME}:latest'.)
EOF
