from groq import Groq
import sys

client = Groq()
completion = client.chat.completions.create(
    model=sys.argv[1],
    messages=[
      {
        "role": "user",
        "content": sys.argv[2]
      }
    ],
    temperature=0,
    max_completion_tokens=1024,
    top_p=0,
    stream=True,
    stop=None
)

for chunk in completion:
    print(chunk.choices[0].delta.content or "", end="")
