"""Example backend route for the widget's token-url (Flask). The client secret never reaches the browser."""
from flask import Flask, jsonify
from treasuryhub_sdk import TreasuryHub

app = Flask(__name__)
th = TreasuryHub("https://th.example.test", "th_your_client_id", open("secret.txt").read().strip())


@app.get("/treasuryhub/token")
def token():
    # check your own user's session here before handing out a token
    return jsonify({"access_token": th._auth(), "expires_in": 600})
