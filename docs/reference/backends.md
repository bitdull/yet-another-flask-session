# Storage backends

## Redis

Requires the `redis` extra. See the [Redis guide](../redis.md).

```{eval-rst}
.. autoclass:: yet_another_flask_session.redis.RedisSessionInterface

   .. automethod:: regenerate
```

## Amazon DynamoDB

Requires the `dynamodb` extra. See the [DynamoDB guide](../dynamodb.md).

```{eval-rst}
.. autoclass:: yet_another_flask_session.dynamodb.DynamoDBSessionInterface

   .. automethod:: regenerate
```
