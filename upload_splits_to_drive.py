#!/usr/bin/env python3
"""
upload_splits_to_drive.py — Upload todays_splits markdown files to Google Drive.

Usage:
  python3 upload_splits_to_drive.py [--splits-dir <path>]

This replaces the GCS sync (gsutil cp) with a Google Drive upload so the same
files can be attached to Gemini prompts via the 'Add from Drive' UI button.

Requirements:
  pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib

First-time setup:
  1. Go to https://console.cloud.google.com/ → APIs & Services → Credentials
  2. Create an OAuth 2.0 Client ID (Desktop app) and download the JSON as
     'client_secret.json' in the same directory as this script.
  3. Run once manually — it will open a browser for you to authorize,
     then save a token file for future runs.
"""

import os
import sys
import glob
import hashlib
import argparse

try:
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload
except ImportError:
    print("ERROR: Missing Google API libraries. Run:")
    print("  pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib")
    sys.exit(1)

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
SCOPES = ["https://www.googleapis.com/auth/drive.file"]
SCRIPT_DIR       = os.path.dirname(os.path.abspath(__file__))
TOKEN_FILE       = os.path.join(SCRIPT_DIR, "drive_token.json")
CLIENT_SECRET    = os.path.join(SCRIPT_DIR, "client_secret.json")

# The Drive folder name where all splits files will be uploaded.
# Set to None to upload to the root of My Drive.
DRIVE_FOLDER_NAME = "betsy_splits"

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------
parser = argparse.ArgumentParser(description="Upload splits markdown files to Google Drive")
parser.add_argument(
    "--splits-dir",
    default=os.path.join(SCRIPT_DIR, "todays_splits"),
    help="Path to the todays_splits directory (default: ./todays_splits)"
)
parser.add_argument(
    "--pattern",
    default="*.md",
    help="Glob pattern for files to upload (default: *.md)"
)
args = parser.parse_args()

splits_dir = args.splits_dir
file_pattern = os.path.join(splits_dir, args.pattern)

# ---------------------------------------------------------------------------
# Authenticate
# ---------------------------------------------------------------------------
def get_credentials():
    creds = None
    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not os.path.exists(CLIENT_SECRET):
                print(f"ERROR: {CLIENT_SECRET} not found.")
                print("Download your OAuth2 client_secret.json from Google Cloud Console.")
                sys.exit(1)
            flow = InstalledAppFlow.from_client_secrets_file(CLIENT_SECRET, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, "w") as token:
            token.write(creds.to_json())
    return creds

creds   = get_credentials()
service = build("drive", "v3", credentials=creds)

# ---------------------------------------------------------------------------
# Ensure the destination folder exists (create if not)
# ---------------------------------------------------------------------------
def get_or_create_folder(service, folder_name):
    if not folder_name:
        return None  # upload to root

    query = (
        f"name='{folder_name}' and "
        "mimeType='application/vnd.google-apps.folder' and "
        "trashed=false"
    )
    results = service.files().list(q=query, fields="files(id, name)").execute()
    folders = results.get("files", [])

    if folders:
        folder_id = folders[0]["id"]
        print(f"[drive] Using existing folder '{folder_name}' (id: {folder_id})")
        return folder_id

    # Create the folder
    folder_metadata = {
        "name": folder_name,
        "mimeType": "application/vnd.google-apps.folder"
    }
    folder = service.files().create(body=folder_metadata, fields="id").execute()
    folder_id = folder["id"]
    print(f"[drive] Created folder '{folder_name}' (id: {folder_id})")
    return folder_id


folder_id = get_or_create_folder(service, DRIVE_FOLDER_NAME)

# ---------------------------------------------------------------------------
# Upload or update each file
# ---------------------------------------------------------------------------
def local_md5(filepath):
    """Return the hex MD5 digest of a local file (matches Drive's md5Checksum)."""
    h = hashlib.md5()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def find_existing_file(service, name, folder_id):
    """Return (file_id, md5Checksum) if a file with this name already exists in the folder."""
    if folder_id:
        query = f"name='{name}' and '{folder_id}' in parents and trashed=false"
    else:
        query = f"name='{name}' and trashed=false"
    results = service.files().list(q=query, fields="files(id, name, md5Checksum)").execute()
    files = results.get("files", [])
    if files:
        return files[0]["id"], files[0].get("md5Checksum")
    return None, None


files_to_upload = sorted(glob.glob(file_pattern))
if not files_to_upload:
    print(f"No files found matching: {file_pattern}")
    sys.exit(0)

print(f"[drive] Uploading {len(files_to_upload)} file(s) from {splits_dir} …")

for filepath in files_to_upload:
    filename  = os.path.basename(filepath)
    mime_type = "text/markdown"

    existing_id, drive_md5 = find_existing_file(service, filename, folder_id)

    if existing_id:
        # Skip upload if the local file is identical to what's already on Drive
        if drive_md5 and local_md5(filepath) == drive_md5:
            print(f"[drive] Unchanged: {filename} (skipped)")
            continue

        # Update the existing file content (same Drive file id → same share link)
        media = MediaFileUpload(filepath, mimetype=mime_type, resumable=False)
        service.files().update(
            fileId=existing_id,
            media_body=media
        ).execute()
        print(f"[drive] Updated  : {filename} (id: {existing_id})")
    else:
        # Create a new file
        media = MediaFileUpload(filepath, mimetype=mime_type, resumable=False)
        file_metadata = {"name": filename}
        if folder_id:
            file_metadata["parents"] = [folder_id]
        created = service.files().create(
            body=file_metadata,
            media_body=media,
            fields="id"
        ).execute()
        print(f"[drive] Uploaded : {filename} (id: {created['id']})")

print("[drive] Done.")
