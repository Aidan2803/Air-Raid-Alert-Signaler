import json
from getpass import getpass
from urllib.request import urlopen

token = getpass("Bot token: ")

with urlopen(
    f"https://api.telegram.org/bot{token}/getUpdates"
) as response:
    data = json.load(response)

for update in data["result"]:
    message = update.get("message")

    if message and message["chat"]["type"] == "private":
        print(message["from"]["id"])