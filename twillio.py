from twilio.rest import Client
import sys
account_sid = 'ACa165629138e4ffb68327e917ce34853e'
auth_token = '9710e0b300eacc88dbdca200d6b1272e'
client = Client(account_sid, auth_token)

message = client.messages \
                .create(
                     body=sys.argv[1],
                     from_='+17326055417',
                     to='+17322663773'
                 )

print(message.sid)
