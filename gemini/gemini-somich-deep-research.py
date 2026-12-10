import os
import sys
import time
import subprocess
from pathlib import Path

from google import genai
from dotenv import load_dotenv

# Load environment variables
load_dotenv()


def resolve_picks_path(default_name):
    candidates = []
    if len(sys.argv) > 1 and sys.argv[1] not in ("", "None"):
        arg_path = Path(sys.argv[1])
        candidates.extend(
            [
                arg_path,
                Path(arg_path.name),
                arg_path.with_suffix(".md"),
                Path(arg_path.name).with_suffix(".md"),
            ]
        )
    candidates.append(Path(default_name))

    for candidate in candidates:
        if candidate.is_file():
            return candidate

    raise FileNotFoundError(
        f"Could not find picks markdown. Tried: {', '.join(str(p) for p in candidates)}"
    )


project = os.environ.get("GOOGLE_CLOUD_PROJECT") or os.environ.get("GCP_PROJECT")
location = os.environ.get("GOOGLE_CLOUD_LOCATION") or "us-central1"
client = genai.Client(vertexai=True, project=project, location=location)

prompt = """Check all of Mike Somich's horse racing picks (using the somich_picks.md file) and see which picks are the best of the bunch and rank them based on corroboration from your own deep handicapping 
as well as the betting splits files provided.
"""

picks_path = resolve_picks_path("somich_picks.md")
picks_text = picks_path.read_text(encoding="utf-8", errors="replace").strip()
prompt = f"{prompt}\n\n--- Attached picks file: {picks_path.name} ---\n{picks_text}\n"

agent_config = {
    "type": "deep-research",
    "thinking_summaries": "none",
    "visualization": "off",
    "collaborative_planning": False,
}

interaction = client.interactions.create(
    input=[
        {"type": "text", "text": prompt},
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
            subprocess.run([sys.executable, "./post_slack.py", slack_message, "--reply-to", message_id, "horse-racing"])
        else:
            subprocess.run([sys.executable, "./post_slack.py", slack_message, "horse-racing"])
        break
    elif interaction.status == "failed":
        print(f"Research failed: {interaction.error}")
        break
    time.sleep(10)
