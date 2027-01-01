# Session interfaces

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

## AWS KMS encrypted cookies

Requires the `kms` extra. See the [KMS guide](../kms.md).

```{eval-rst}
.. autoclass:: yet_another_flask_session.kms.KMSCookieSessionInterface

   .. automethod:: regenerate
```
