from twilio.rest import Client
import sys
account_sid = 'ACe5a608f73e0d37299208b99537be54a2'
auth_token = '7efc6283f2987356a93517a4c73e329c'
client = Client(account_sid, auth_token)

message = client.messages \
                .create(
                     body=sys.argv[1],
                     from_='whatsapp:+14155238886',
                     to='whatsapp:+17322663773'
                 )

print(message.sid)
