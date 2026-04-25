#!/usr/bin/env python3

import warnings
warnings.filterwarnings("ignore", category=RuntimeWarning, module="google_crc32c")

import os
from google.cloud.storage import Client, transfer_manager

def upload_directory_parallel(bucket_name, source_directory):
    """Uploads all files in a directory to GCS in parallel."""
    storage_client = Client()
    bucket = storage_client.bucket(bucket_name)

    # Get a list of all files in the directory
    filenames = [f for f in os.listdir(source_directory) if os.path.isfile(os.path.join(source_directory, f)) and f.endswith('.md')]

    # This helper manages threads/processes for you
    results = transfer_manager.upload_many_from_filenames(
        bucket, 
        filenames, 
        source_directory=source_directory,
        blob_name_prefix="todays_splits/",
        max_workers=2  # Adjust based on your CPU/Network
    )

    for name, result in zip(filenames, results):
        if isinstance(result, Exception):
            print(f"Failed to upload {name}: {result}")
        else:
            print(f"Successfully uploaded {name}")

# Usage
if __name__ == '__main__':
    upload_directory_parallel("betsy-gpt-data", "./todays_splits")