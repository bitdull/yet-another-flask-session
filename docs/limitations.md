# Scope and limitations

Yet Another Flask Session is an alpha library for Flask's server-side
session storage. It implements the same session behaviour with Redis and
DynamoDB, but is deliberately not a general-purpose authentication system
or storage framework.

- Python 3.12+ and Flask 3.1.3+ are supported. Only synchronous backend
  clients are supported.
- Redis 6.2+ and DynamoDB with the documented table schema are supported.
  Provisioning, credentials and SDK configuration belong to the application.
- Concurrent modifications use last-write-wins, without distributed locks
  or field merging. Revocation does not cancel already-authorised in-flight
  requests.
- Flask's existing lifetime settings are used. There is no additional
  absolute lifetime, idle timeout or configuration framework.
- There is no automatic migration from Flask's cookie sessions or other
  server-side session libraries, including Flask-Session.
- Only Flask's Tagged JSON format is used. Arbitrary serializers,
  application-level encryption and header-based session identifiers are not
  provided.
- User-wide revocation and session management dashboards are not provided.
- Store availability, replication, eviction, durability, capacity, security
  and application-level authorisation are external responsibilities.

See [Security](security.md) and the [design rationale](https://github.com/bitdull/yet-another-flask-session/blob/main/WHY.md)
for the security boundary and reasons for these decisions.
