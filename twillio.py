#!/usr/bin/env python3
from twilio.rest import Client
import sys
account_sid = 'ACebe492f73f736a08c1df17c618377794'
auth_token = 'f44fc22d048c978c34cfbb0ae5e1fdfc'
client = Client(account_sid, auth_token)

message = client.messages \
                .create(
                     body=sys.argv[1],
                     from_='+12566678175',
                     to='+19086711711'
                 )

print((message.sid))
