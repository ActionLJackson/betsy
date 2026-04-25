#!/usr/bin/env python3
from vertexai.generative_models import GenerativeModel, Part
from vertexai.preview import caching

def get_parts_from_prefix(bucket_name, prefix):
    storage_client = storage.Client()
    blobs = storage_client.list_blobs(bucket_name, prefix=prefix)
    
    parts = []
    for blob in blobs:
        # Filter for specific file types if needed
        if blob.name.endswith(".pdf"):
            parts.append(Part.from_uri(f"gs://{bucket_name}/{blob.name}", mime_type="application/pdf"))
    return parts

# Usage
my_parts = get_parts_from_prefix("betsy-gpt-data", "todays_splits/")
my_parts.append("Summarize all these files.")

# 1. Create the cache once (it lasts 60 mins by default, but you can extend it)
cached_content = caching.CachedContent.create(
    model_name="gemini-3.1-pro-preview",
    system_instruction="You are an analyst for the attached financial reports.",
    contents=[Part.from_uri("gs://betsy-gpt-data/todays_splits/vsin.picks.html", mime_type="application/pdf")],
    ttl=3600 # Time to live in seconds
)

# 2. Use the cache in your calls
model = GenerativeModel.from_cached_content(cached_content=cached_content)
response = model.generate_content("Summarize the Q3 risks mentioned in the report.")