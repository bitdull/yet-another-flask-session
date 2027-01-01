from __future__ import annotations

import math
import time
from typing import TYPE_CHECKING

from botocore.exceptions import ClientError

from ._session import _ServerSessionInterface

if TYPE_CHECKING:
    from mypy_boto3_dynamodb import DynamoDBClient
    from mypy_boto3_dynamodb.type_defs import AttributeValueTypeDef


class DynamoDBSessionInterface(_ServerSessionInterface):
    """Store Flask sessions in a caller-provisioned DynamoDB table."""

    def __init__(
        self,
        client: DynamoDBClient,
        *,
        table_name: str,
        key_prefix: str = "",
    ) -> None:
        super().__init__(key_prefix=key_prefix, backend="dynamodb")
        self._client = client
        self._table_name = table_name

    def _load(self, key: str) -> bytes | None:
        response = self._client.get_item(
            TableName=self._table_name,
            Key=self._primary_key(key),
            ConsistentRead=True,
        )
        item = response.get("Item")
        if item is None:
            return None
        # TTL deletion is asynchronous; reject expired items independently.
        if int(item["expires_at"]["N"]) <= time.time():
            return None
        return bytes(item["data"]["B"])

    def _create(self, key: str, data: bytes, lifetime_seconds: float) -> bool:
        try:
            self._client.put_item(
                TableName=self._table_name,
                Item=self._item(key, data, lifetime_seconds),
                ConditionExpression="attribute_not_exists(session_key)",
            )
        except ClientError as error:
            if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def _update(self, key: str, data: bytes, lifetime_seconds: float) -> bool:
        try:
            self._client.put_item(
                TableName=self._table_name,
                Item=self._item(key, data, lifetime_seconds),
                ConditionExpression="expires_at > :now",
                ExpressionAttributeValues=self._now(),
            )
        except ClientError as error:
            if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def _refresh(self, key: str, lifetime_seconds: float) -> bool:
        try:
            self._client.update_item(
                TableName=self._table_name,
                Key=self._primary_key(key),
                UpdateExpression="SET expires_at = :expires",
                ConditionExpression="expires_at > :now",
                ExpressionAttributeValues={
                    **self._now(),
                    ":expires": {"N": str(math.ceil(time.time() + lifetime_seconds))},
                },
            )
        except ClientError as error:
            if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def _delete(self, key: str) -> bool:
        try:
            self._client.delete_item(
                TableName=self._table_name,
                Key=self._primary_key(key),
                ConditionExpression="expires_at > :now",
                ExpressionAttributeValues=self._now(),
            )
        except ClientError as error:
            if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
        return True

    @staticmethod
    def _primary_key(key: str) -> dict[str, AttributeValueTypeDef]:
        return {"session_key": {"S": key}}

    @staticmethod
    def _now() -> dict[str, AttributeValueTypeDef]:
        return {":now": {"N": str(int(time.time()))}}

    def _item(self, key: str, data: bytes, lifetime_seconds: float) -> dict[str, AttributeValueTypeDef]:
        return {
            **self._primary_key(key),
            "data": {"B": data},
            "expires_at": {"N": str(math.ceil(time.time() + lifetime_seconds))},
        }
