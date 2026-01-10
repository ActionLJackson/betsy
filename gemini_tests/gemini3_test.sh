cat << EOF > request.json
{
    "contents": [
        {
            "role": "user",
            "parts": [
                {
                    "text": "Hello, What version of Gemini are you running?"
                }
            ]
        }
    ]
    , "systemInstruction": {
        "parts": [
            {
                "text": "Dig deep and try to find some good hidden advantages in the following bet: $1. Also consider the hidden advantages of the opposite side of the bet. If in the end you strongly agree this a good value bet, please emit the keyword MAD_GOOD_BET at the end of the conclusion paragraph. If you strongly disagree enough to bet the opposite please emit VERY_BAD_BET at the end. Anything other than strong agreement or disagreement do not emit these keywords anywhere or even discuss those words anywhere in the output becuase I'm grepping the output for it to see if you strongly agree or disagree, thanks! One last note, if its a LIVE bet or 2H bet, please search for the halftime score and statistics and take this into account in your analysis."
            }
      ]
    }
    , "generationConfig": {
        "temperature": 1
        ,"maxOutputTokens": 65535
        ,"topP": 0.95
        ,"thinkingConfig": {
            "thinkingLevel": "HIGH"
        }
    },
    "safetySettings": [
        {
            "category": "HARM_CATEGORY_HATE_SPEECH",
            "threshold": "OFF"
        },
        {
            "category": "HARM_CATEGORY_DANGEROUS_CONTENT",
            "threshold": "OFF"
        },
        {
            "category": "HARM_CATEGORY_SEXUALLY_EXPLICIT",
            "threshold": "OFF"
        },
        {
            "category": "HARM_CATEGORY_HARASSMENT",
            "threshold": "OFF"
        }
    ]
}
EOF

API_KEY="$AQ.Ab8RN6KR_2Dyx5k9kCobwANRNjjTY2lwjq0mjNNvPgxbVcj_ow" 
API_ENDPOINT="aiplatform.googleapis.com"
MODEL_ID="gemini-3-pro-preview"
GENERATE_CONTENT_API="generateContent"

curl \
-X POST \
-H "Content-Type: application/json" \
"https://${API_ENDPOINT}/v1/publishers/google/models/${MODEL_ID}:${GENERATE_CONTENT_API}?key=${API_KEY}" -d '@request.json'