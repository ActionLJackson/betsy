#!/usr/bin/env python3
"""Selective cache migration script to compress JSON and HTML cache files into .gz format."""

import glob
import gzip
import os
import shutil


def compress_file(src_path, dst_path):
    if os.path.exists(dst_path) and os.path.getsize(dst_path) > 0:
        try:
            with gzip.open(dst_path, "rb") as f_check:
                f_check.read(10)
            os.remove(src_path)
            return
        except Exception:
            pass
    print(f"Compressing {os.path.basename(src_path)} -> {os.path.basename(dst_path)}...")
    tmp_path = dst_path + ".tmp"
    with open(src_path, "rb") as f_in:
        with gzip.open(tmp_path, "wb") as f_out:
            shutil.copyfileobj(f_in, f_out)
    with gzip.open(tmp_path, "rb") as f_check:
        f_check.read(10)
    os.replace(tmp_path, dst_path)
    os.remove(src_path)


def main():
    repo_dir = os.path.dirname(os.path.realpath(__file__))

    # 1. pikkit_splits/response_*.json
    pikkit_dir = os.path.join(repo_dir, "pikkit_splits")
    json_files = glob.glob(os.path.join(pikkit_dir, "response_*.json"))
    print(f"Found {len(json_files)} uncompressed Pikkit JSON files in {pikkit_dir}.")
    for json_file in json_files:
        if json_file.endswith(".json.gz"):
            continue
        gz_path = json_file + ".gz"
        compress_file(json_file, gz_path)

    # 2. selenium/dk-*.html and selenium/circa-*.html
    selenium_dir = os.path.join(repo_dir, "selenium")
    html_patterns = [
        os.path.join(selenium_dir, "dk-*.html"),
        os.path.join(selenium_dir, "circa-*.html"),
    ]
    html_files = []
    for pat in html_patterns:
        html_files.extend(glob.glob(pat))

    print(f"Found {len(html_files)} uncompressed DK/Circa HTML files in {selenium_dir}.")
    for html_file in html_files:
        if html_file.endswith(".html.gz"):
            continue
        gz_path = html_file + ".gz"
        compress_file(html_file, gz_path)

    print("Migration complete!")


if __name__ == "__main__":
    main()
