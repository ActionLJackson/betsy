#!/usr/bin/env python3
import os
import sys

import google.auth
from google.auth.exceptions import DefaultCredentialsError


API_KEY_ENV_VARS = (
    "GOOGLE_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_GENAI_API_KEY",
    "GENAI_API_KEY",
)


def discard_api_key_env(log_prefix):
    removed = []
    for key in API_KEY_ENV_VARS:
        if os.environ.pop(key, None) is not None:
            removed.append(key)
    if removed:
        print(
            f"[{log_prefix}] Ignoring API-key env var(s) for Vertex ADC auth: {', '.join(removed)}",
            file=sys.stderr,
        )


def init_vertexai_with_adc(vertexai, project, location, log_prefix):
    discard_api_key_env(log_prefix)
    try:
        credentials, adc_project = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
    except DefaultCredentialsError as exc:
        print(
            f"[{log_prefix}] ERROR: Google Application Default Credentials were not found. "
            "Set GOOGLE_APPLICATION_CREDENTIALS to the service-account JSON path for cron, "
            f"or run gcloud auth application-default login. Details: {exc}",
            file=sys.stderr,
        )
        raise

    project = project or adc_project
    if not project:
        raise RuntimeError(
            "Google Cloud project is not configured. Set GOOGLE_CLOUD_PROJECT or GCP_PROJECT."
        )

    vertexai.init(project=project, location=location, credentials=credentials)
    details = [
        f"project={project}",
        f"location={location}",
        f"credentials={credentials.__class__.__module__}.{credentials.__class__.__name__}",
        f"source={os.environ.get('GOOGLE_APPLICATION_CREDENTIALS') or 'well-known ADC/metadata'}",
    ]
    service_account = getattr(credentials, "service_account_email", None)
    if service_account:
        details.append(f"service_account={service_account}")
    quota_project = getattr(credentials, "quota_project_id", None)
    if quota_project:
        details.append(f"quota_project={quota_project}")
    print(f"[{log_prefix}] Vertex AI ADC auth: " + "; ".join(details), file=sys.stderr)
    return project
