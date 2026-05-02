import requests


def fetch_gcs_context(bucket_name):
    client = storage.Client()
    context_chunks = []
    for blob in client.bucket(bucket_name).list_blobs():
        text = blob.download_as_text()
        context_chunks.append(f"[{blob.name}]:\n{text[:2000]}")  # trim if needed
    return "\n\n".join(context_chunks)

def search(query):
    context = fetch_gcs_context("betsy-gpt-data")
    augmented_query = f"Use this context:\n{context}\n\nQuestion: {query}"
    return requests.post("http://localhost:3000/api/search", json={
        "query": augmented_query,
        "focusMode": "webSearch",
        "chatModel": {"provider": "openai", "model": "gpt-4o-mini"},
        "embeddingModel": {"provider": "openai", "model": "text-embedding-3-small"}
    }).json()