import base64
import hashlib

import pytest
from flask import Flask

from yet_another_flask_session.dynamodb import DynamoDBSessionInterface


@pytest.mark.parametrize("prefix", ["", "myapp:"])
def test_partition_key_prefix(dynamodb_interface, prefix):
    app = Flask(__name__)
    client = dynamodb_interface._client
    table = dynamodb_interface._table_name
    app.session_interface = (
        DynamoDBSessionInterface(client, table_name=table, key_prefix=prefix) if prefix else dynamodb_interface
    )
    browser = app.test_client()
    with browser.session_transaction() as session:
        session["value"] = "stored"
    sid = browser.get_cookie("session").value
    digest = base64.urlsafe_b64encode(hashlib.sha256(sid.encode("ascii")).digest()).decode("ascii").rstrip("=")
    key = {"session_key": {"S": prefix + digest}}
    item = client.get_item(TableName=table, Key=key, ConsistentRead=True)["Item"]
    assert item["data"]["B"] == b'{"value":"stored"}'
    assert "Item" not in client.get_item(
        TableName=table,
        Key={"session_key": {"S": "session:" + digest}},
        ConsistentRead=True,
    )
