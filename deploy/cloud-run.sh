#!/usr/bin/env bash
set -euo pipefail

SERVICE_NAME="${SERVICE_NAME:-csc-play}"
REGION="${REGION:-asia-southeast1}"
MAX_INSTANCES="${MAX_INSTANCES:-5}"
CONCURRENCY="${CONCURRENCY:-4}"
MAX_ENGINE_SLOTS="${CSC_PLAY_MAX_ENGINE_SLOTS:-2}"

: "${GCS_LEXICON_BUCKET:?Set GCS_LEXICON_BUCKET to the private GCS bucket containing csw24.txt}"

args=(
  run deploy "$SERVICE_NAME"
  --source .
  --region "$REGION"
  --platform managed
  --allow-unauthenticated
  --min-instances 0
  --max-instances "$MAX_INSTANCES"
  --cpu 2
  --memory 1Gi
  --concurrency "$CONCURRENCY"
  --timeout 120
  --execution-environment gen2
  --add-volume "name=lexicon,type=cloud-storage,bucket=${GCS_LEXICON_BUCKET},readonly=true"
  --add-volume-mount "volume=lexicon,mount-path=/data"
)

if [[ -n "${DATABASE_URL_SECRET:-}" ]]; then
  args+=(
    --set-env-vars "CSC_PLAY_WORD_LIST=/data/csw24.txt,CSC_PLAY_MAX_ENGINE_SLOTS=${MAX_ENGINE_SLOTS}"
    --set-secrets "DATABASE_URL=${DATABASE_URL_SECRET}"
  )
elif [[ -n "${DATABASE_URL:-}" ]]; then
  args+=(
    --set-env-vars "CSC_PLAY_WORD_LIST=/data/csw24.txt,CSC_PLAY_MAX_ENGINE_SLOTS=${MAX_ENGINE_SLOTS},DATABASE_URL=${DATABASE_URL}"
  )
else
  echo "Set DATABASE_URL_SECRET (recommended, e.g. csc-play-database-url:latest) or DATABASE_URL." >&2
  exit 1
fi

if [[ -n "${GCP_PROJECT_ID:-}" ]]; then
  args+=(--project "$GCP_PROJECT_ID")
fi

exec gcloud "${args[@]}"
