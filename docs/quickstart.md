# Quickstart

This quickstart covers Redis and DynamoDB server-side sessions. The browser
retains only an opaque session identifier; Flask application code continues
to use `session` as usual. For encrypted client-side sessions without a
persistent store, see the [AWS KMS guide](kms.md).

## Configure the application

Create a client for your chosen backend and assign the interface to
`app.session_interface`. For Redis, the following example uses a local
server.

```python
from flask import Flask, session
from redis import Redis
from yet_another_flask_session.redis import RedisSessionInterface

app = Flask(__name__)
app.session_interface = RedisSessionInterface(
    client=Redis.from_url("redis://localhost:6379"),
    key_prefix="myapp:session:",
)

@app.get("/count")
def count():
    session["count"] = session.get("count", 0) + 1
    return str(session["count"])
```

With DynamoDB, the only change is the interface and its client. See the
[DynamoDB guide](dynamodb.md) for table provisioning.

```python
import boto3
from yet_another_flask_session.dynamodb import DynamoDBSessionInterface

app.session_interface = DynamoDBSessionInterface(
    client=boto3.client("dynamodb"),
    table_name="sessions",
)
```

Configure [cookie security](security.md) for production before serving
requests. The local HTTP example above intentionally uses Flask's defaults.

## Try a session without a Redis server

This executable example uses fakeredis, a test double for Redis, and
Flask's test client. It does not require a network connection, a running
Redis server or AWS credentials. The example sets Flask's root path explicitly
because it runs in an interactive doctest rather than a Python module.

```shell
pip install 'yet-another-flask-session[redis]' fakeredis
```

```{doctest}
>>> from fakeredis import FakeRedis
>>> from flask import Flask, session
>>> from yet_another_flask_session.redis import RedisSessionInterface
>>> app = Flask("example", root_path=".")
>>> interface = RedisSessionInterface(FakeRedis())
>>> app.session_interface = interface
>>>
>>> @app.get("/count")
... def count():
...     session["count"] = session.get("count", 0) + 1
...     return str(session["count"])
>>>
>>> browser = app.test_client()
>>> browser.get("/count").text
'1'
>>> browser.get("/count").text
'2'
>>> another_browser = app.test_client()
>>> another_browser.get("/count").text
'1'
```

The two test clients have independent session cookies and therefore
independent server-side sessions.

## Rotate an identifier and end a session

Flask's usual login pattern clears the session and sets the authenticated
user. The identifier rotates automatically when a cleared session is
repopulated. For authentication or privilege changes that retain the
existing dictionary, explicitly rotate the identifier.

In a real application, rotation belongs inside the successful authentication
or privilege-change handler. The demonstration below starts a fresh Flask
application and uses test-only routes to exercise the lifecycle:

```{testcode}
app = Flask("example", root_path=".")
app.session_interface = interface

@app.post("/start")
def start():
    session["user_id"] = "example-user"
    return "started"

@app.post("/rotate")
def rotate():
    interface.regenerate(session)
    return "rotated"

@app.post("/logout")
def logout():
    session.clear()
    return "logged out"

browser = app.test_client()
assert browser.post("/start").text == "started"
old_identifier = browser.get_cookie("session").value
assert browser.post("/rotate").text == "rotated"
assert browser.get_cookie("session").value != old_identifier
with browser.session_transaction() as current_session:
    assert current_session["user_id"] == "example-user"
assert browser.post("/logout").text == "logged out"
assert browser.get_cookie("session") is None
```

See [Working with sessions](sessions.md) for permanence, expiration,
rotation and concurrent requests.
