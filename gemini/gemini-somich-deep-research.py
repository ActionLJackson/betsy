import os
import sys
import time
import subprocess
from google import genai
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

project = os.environ.get("GOOGLE_CLOUD_PROJECT") or os.environ.get("GCP_PROJECT")
location = os.environ.get("GOOGLE_CLOUD_LOCATION") or "us-central1"
client = genai.Client(vertexai=True, project=project, location=location)

prompt = """Check all of Mike Somich's horse racing picks (using the somich_picks.md file) and see which picks are the best of the bunch and rank them based on corroboration from your own deep handicapping 
as well as the betting splits files provided.
"""

uploaded_file1 = client.files.upload(file="somich_picks.md", config=dict(mime_type='text/markdown'))
agent_config = {
    "type": "deep-research",
    "thinking_summaries": "none",
    "visualization": "off",
    "collaborative_planning": False,
}

interaction = client.interactions.create(
    input=[
        {"type": "text", "text": prompt},
        {"type": "document", "uri": uploaded_file1.uri, "mime_type": uploaded_file1.mime_type},
    ],
    agent="deep-research-preview-04-2026",
    agent_config=agent_config,
    background=True,
    tools=[{"type": "google_search"}]
)

print(f"Research started: {interaction.id}")

while True:
    interaction = client.interactions.get(interaction.id)
    if interaction.status == "completed":
        if hasattr(interaction, "steps") and interaction.steps:
            result_text = interaction.steps[-1].content[0].text
        elif hasattr(interaction, "output_text") and interaction.output_text:
            result_text = interaction.output_text
        elif hasattr(interaction, "outputs") and interaction.outputs:
            result_text = interaction.outputs[-1].text
        else:
            result_text = str(interaction)
            
        print(result_text)
        
        # Save output
        with open("gemini_somich_output.md", "w", encoding="utf-8") as f:
            f.write(result_text)
            
        # Post to Slack
        message_id = sys.argv[2] if len(sys.argv) > 2 and sys.argv[2] != "None" else None
        slack_message = f"*== Gemini Deep Research: Mike Somich's Horse Racing Analysis ==*\n\n{result_text}"
        
        if message_id:
            subprocess.run(["./post_slack.py", slack_message, "--reply-to", message_id, "horse-racing"])
        else:
            subprocess.run(["./post_slack.py", slack_message, "horse-racing"])
        break
    elif interaction.status == "failed":
        print(f"Research failed: {interaction.error}")
        break
    time.sleep(10)
