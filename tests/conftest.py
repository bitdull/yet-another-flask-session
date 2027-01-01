import os
import time
from contextlib import nullcontext
from uuid import uuid4

import boto3
import pytest
from fakeredis import FakeRedis
from moto import mock_aws
from redis import Redis

from yet_another_flask_session.dynamodb import DynamoDBSessionInterface
from yet_another_flask_session.redis import RedisSessionInterface


@pytest.fixture
def redis_interface():
    url = os.environ.get("TEST_REDIS_URL")
    client = Redis.from_url(url) if url else FakeRedis()
    prefix = f"test:{uuid4().hex}:"
    yield RedisSessionInterface(client, key_prefix=prefix)
    keys = list(client.scan_iter(match=f"{prefix}*"))
    if keys:
        client.delete(*keys)
    client.close()


@pytest.fixture
def dynamodb_interface():
    endpoint = os.environ.get("TEST_DYNAMODB_ENDPOINT")
    with nullcontext() if endpoint else mock_aws():
        client = boto3.client(
            "dynamodb",
            endpoint_url=endpoint,
            region_name="us-east-1",
            aws_access_key_id="test",
            aws_secret_access_key="test",
        )
        table = f"sessions-{uuid4().hex}"
        client.create_table(
            TableName=table,
            KeySchema=[{"AttributeName": "session_key", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "session_key", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        client.get_waiter("table_exists").wait(TableName=table)
        yield DynamoDBSessionInterface(client, table_name=table)
        client.delete_table(TableName=table)
        client.close()


@pytest.fixture(params=["redis", "dynamodb"])
def interface(request):
    """Run the same contract against both stores."""
    return request.getfixturevalue(f"{request.param}_interface")


@pytest.fixture
def expire(interface):
    def set_expired(key):
        if isinstance(interface, RedisSessionInterface):
            interface._client.expireat(key, int(time.time()) - 1)
        else:
            # Keep an expired item physically present, as DynamoDB TTL can do.
            interface._client.update_item(
                TableName=interface._table_name,
                Key={"session_key": {"S": key}},
                UpdateExpression="SET expires_at = :expired",
                ExpressionAttributeValues={":expired": {"N": "1"}},
            )

    return set_expired


def dynamodb_record(interface, key):
    result = interface._client.get_item(
        TableName=interface._table_name,
        Key={"session_key": {"S": key}},
        ConsistentRead=True,
    )
    return result.get("Item")


@pytest.fixture
def raw_record(interface):
    def read(key):
        if isinstance(interface, RedisSessionInterface):
            return interface._client.get(key)
        item = dynamodb_record(interface, key)
        return item["data"]["B"] if item else None

    return read


@pytest.fixture
def remaining_lifetime(interface):
    def read(key):
        if isinstance(interface, RedisSessionInterface):
            return interface._client.ttl(key)
        return int(dynamodb_record(interface, key)["expires_at"]["N"]) - int(time.time())

    return read
