import json, websocket  # pip install websocket-client

def on_message(ws, raw):
    msg = json.loads(raw)
    if msg["type"] != "heartbeat":
        print(msg["type"], msg)

    "wss://ws.sharpapi.io/?api_key=sk_live_AmR5DW5k3VNxT9HpLuzgpL&channels=ev",
    on_message=on_message,
)
ws.run_forever()