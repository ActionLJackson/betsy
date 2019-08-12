from twilio.rest import Client
import sys
account_sid = 'ACc881813ca9d6f087924241293f22ae7e'
auth_token = '7e06ebdeb3f9467dd1db5a7473163a64'
client = Client(account_sid, auth_token)

message = client.messages \
                .create(
                     body=sys.argv[1],
                     from_='+13178861711',
                     to='+19086711711'
                 )

print(message.sid)
