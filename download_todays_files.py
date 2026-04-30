#!/usr/bin/env python3

import warnings
warnings.filterwarnings("ignore", category=RuntimeWarning, module="google_crc32c")

import os
from google.cloud.storage import Client, transfer_manager

def download_directory_parallel(bucket_name, gcs_prefix, dest_directory):
    """Downloads all .md files under a GCS prefix into dest_directory in parallel."""
    storage_client = Client()
    bucket = storage_client.bucket(bucket_name)

    os.makedirs(dest_directory, exist_ok=True)

    # List all blobs under the prefix and filter to .md files
    blobs = list(bucket.list_blobs(prefix=gcs_prefix))
    md_blobs = [b for b in blobs if b.name.endswith(".md")]

    if not md_blobs:
        print(f"No .md files found under gs://{bucket_name}/{gcs_prefix}")
        return

    # Strip the prefix so the local filename is just the basename
    blob_names = [b.name for b in md_blobs]

    results = transfer_manager.download_many_to_path(
        bucket,
        blob_names,
        destination_directory=dest_directory,
        blob_name_prefix=gcs_prefix,   # stripped from local path
        max_workers=2,
    )

    for blob_name, result in zip(blob_names, results):
        local_name = blob_name[len(gcs_prefix):]
        if isinstance(result, Exception):
            print(f"Failed to download {local_name}: {result}")
        else:
            print(f"Downloaded {local_name}")

if __name__ == "__main__":
    download_directory_parallel("betsy-gpt-data", "todays_splits/", "./todays_splits")
