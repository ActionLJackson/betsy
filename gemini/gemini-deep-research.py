import time
from google import genai

#client = genai.Client(api_key="AIzaSyBysBQDovCZAptbxwiMp9n-VLfmkgCbvt8")
client = genai.Client(api_key="AQ.Ab8RN6KR_2Dyx5k9kCobwANRNjjTY2lwjq0mjNNvPgxbVcj_ow")

prompt = """Check all of Johnathan's picks (using the jd_picks.md file that is linked in the google drivea and see which 1 unit+ picks are the best of the bunch and rank them based on corroboration from your own deep handicapping 
as well as the nhl betting splits attached through shared files on my google drive.
pikkit_nhl.md, dk.all.md, and circa.all.md should have 3 sources of betting splits to use. 
"""
uploaded_file1 = client.files.upload(file="jd_picks.md", config=dict(mime_type='text/markdown'))
uploaded_file2 = client.files.upload(file="../todays_splits/dk.all.md", config=dict(mime_type='text/markdown'))
uploaded_file3 = client.files.upload(file="../todays_splits/pikkit_nhl.md", config=dict(mime_type='text/markdown'))
uploaded_file4 = client.files.upload(file="../todays_splits/circa.all.md", config=dict(mime_type='text/markdown'))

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
        {"type": "document", "uri": uploaded_file2.uri, "mime_type": uploaded_file2.mime_type},
        {"type": "document", "uri": uploaded_file3.uri, "mime_type": uploaded_file3.mime_type},
        {"type": "document", "uri": uploaded_file4.uri, "mime_type": uploaded_file4.mime_type}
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
        print(interaction.steps[-1].content[0].text)
        with open("gemini_output.md", "w") as f:
            f.write(interaction.steps[-1].content[0].text.encode('utf-8'))
        break
    elif interaction.status == "failed":
        print(f"Research failed: {interaction.error}")
        break
    time.sleep(10)
