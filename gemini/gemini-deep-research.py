import time
from google import genai

client = genai.Client()

prompt = """Check all of Johnathan's picks and see which 1 unit+ picks are the best of the bunch and rank them based on corroboration from your own deep handicapping 
as well as the nhl betting splits attached through shared files on my google drive.
pikkit_<sport>.md, dk.all.md, and circa.all.md should have 3 sources of betting splits to use. 
"""

agent_config = {
    "type": "deep-research",
    "thinking_summaries": "none",
    "visualization": "false",
    "collaborative_planning": False,
}
interaction = client.interactions.create(
    input=[
        {"type": "text", "text": prompt},
        {"type": "text", "uri": "https://drive.google.com/file/d/1Weca8t37aCcmjJJ8mR5nDiHSpz2p-ELA/view?usp=sharing", "mime_type": "text/markdown"},
        {"type": "text", "uri": "https://drive.google.com/file/d/15Nu8EASHavE5N2WWIlKx2Xm292c6Dpxb/view?usp=sharing", "mime_type": "text/markdown"},
        {"type": "text", "uri": "https://drive.google.com/file/d/1HBAEV3L_nLi_Oat7XMBnda4wiGtMfpOE/view?usp=sharing", "mime_type": "text/markdown"},
        {"type": "text", "uri": "https://drive.google.com/file/d/1_9tUtdDbmufDg1SzXEaaDxXbEEunHsHT/view?usp=sharing", "mime_type": "text/markdown"}
    ],
    agent="deep-research-preview-04-2026",
    agent_config=agent_config,
    background=True
)

print(f"Research started: {interaction.id}")

while True:
    interaction = client.interactions.get(interaction.id)
    if interaction.status == "completed":
        print(interaction.steps[-1].content[0].text)
        break
    elif interaction.status == "failed":
        print(f"Research failed: {interaction.error}")
        break
    time.sleep(10)
