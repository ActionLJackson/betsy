#!/usr/bin/env python3
"""
download_splits_from_drive.py — Download markdown files from Google Drive to local todays_splits/.

Usage:
  python3 download_splits_from_drive.py [--splits-dir <path>] [--pattern <glob>]

This is the analogue to upload_splits_to_drive.py — it reads all .md files from
the betsy_splits Drive folder and writes them to the local splits directory,
skipping any file whose MD5 already matches what's on Drive.

Requirements:
  pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib

First-time setup:
  Same client_secret.json / drive_token.json as upload_splits_to_drive.py.
  The token is reused automatically if it already exists.
"""

import os
import sys
import hashlib
import argparse
import io

try:
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaIoBaseDownload
except ImportError:
    print("ERROR: Missing Google API libraries. Run:")
    print("  pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib")
    sys.exit(1)

# ---------------------------------------------------------------------------
# Config  (mirrors upload_splits_to_drive.py)
# ---------------------------------------------------------------------------
SCOPES            = ["https://www.googleapis.com/auth/drive.file"]
SCRIPT_DIR        = os.path.dirname(os.path.abspath(__file__))
TOKEN_FILE        = os.path.join(SCRIPT_DIR, "drive_token.json")
CLIENT_SECRET     = os.path.join(SCRIPT_DIR, "client_secret.json")
DRIVE_FOLDER_NAME = "betsy_splits"

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------
parser = argparse.ArgumentParser(description="Download splits markdown files from Google Drive")
parser.add_argument(
    "--splits-dir",
    default=os.path.join(SCRIPT_DIR, "todays_splits"),
    help="Local directory to write files into (default: ./todays_splits)"
)
parser.add_argument(
    "--pattern",
    default="*.md",
    help="Only download files whose names match this suffix (default: *.md)"
)
args = parser.parse_args()

dest_dir = args.splits_dir
os.makedirs(dest_dir, exist_ok=True)

# ---------------------------------------------------------------------------
# Authenticate  (same flow as upload script — reuses existing token)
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
# Find the Drive folder
# ---------------------------------------------------------------------------
def get_folder_id(service, folder_name):
    if not folder_name:
        return None
    query = (
        f"name='{folder_name}' and "
        "mimeType='application/vnd.google-apps.folder' and "
        "trashed=false"
    )
    results = service.files().list(q=query, fields="files(id, name)").execute()
    folders = results.get("files", [])
    if not folders:
        print(f"[drive] ERROR: Folder '{folder_name}' not found on Drive.")
        sys.exit(1)
    folder_id = folders[0]["id"]
    print(f"[drive] Found folder '{folder_name}' (id: {folder_id})")
    return folder_id

folder_id = get_folder_id(service, DRIVE_FOLDER_NAME)

# ---------------------------------------------------------------------------
# List all .md files in the folder
# ---------------------------------------------------------------------------
def list_drive_files(service, folder_id):
    """Return list of dicts with id, name, md5Checksum for all .md files in folder."""
    if folder_id:
        query = f"'{folder_id}' in parents and trashed=false"
    else:
        query = "trashed=false"

    all_files = []
    page_token = None
    while True:
        kwargs = dict(q=query, fields="nextPageToken, files(id, name, md5Checksum)", pageSize=100)
        if page_token:
            kwargs["pageToken"] = page_token
        response = service.files().list(**kwargs).execute()
        all_files.extend(response.get("files", []))
        page_token = response.get("nextPageToken")
        if not page_token:
            break

    return [f for f in all_files if f["name"].endswith(".md")]

# ---------------------------------------------------------------------------
# MD5 of a local file (matches Drive's md5Checksum field)
# ---------------------------------------------------------------------------
def local_md5(filepath):
    h = hashlib.md5()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()

# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------
drive_files = list_drive_files(service, folder_id)
if not drive_files:
    print(f"[drive] No .md files found in '{DRIVE_FOLDER_NAME}'.")
    sys.exit(0)

print(f"[drive] Downloading {len(drive_files)} file(s) to {dest_dir} …")

for f in drive_files:
    filename    = f["name"]
    file_id     = f["id"]
    drive_md5   = f.get("md5Checksum")
    local_path  = os.path.join(dest_dir, filename)

    # Skip if local copy is already identical
    if drive_md5 and os.path.isfile(local_path) and local_md5(local_path) == drive_md5:
        print(f"[drive] Unchanged: {filename} (skipped)")
        continue

    request = service.files().get_media(fileId=file_id)
    buf = io.BytesIO()
    downloader = MediaIoBaseDownload(buf, request)
    done = False
    while not done:
        _, done = downloader.next_chunk()

    with open(local_path, "wb") as out:
        out.write(buf.getvalue())
    print(f"[drive] Downloaded: {filename}")

print("[drive] Done.")
