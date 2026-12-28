"""PostgreSQL-backed shared usage guard for multi-instance deployments.

This backend preserves SQLiteUsageGuard's public API and policy while using
PostgreSQL transactions and a singleton row lock to serialize reservations
across concurrent workers and application replicas.
"""

from duo_core import SQLiteUsageGuard


class _PostgresConnection:
    """Small DB-API adapter for the SQL statements shared with SQLiteUsageGuard."""

    def __init__(self, connection):
        self._connection = connection

    def execute(self, query, parameters=()):
        statement = query.strip()
        if statement.upper() == "BEGIN IMMEDIATE":
            # Lock the shared clock row for the full transaction. This makes
            # quota count-and-insert decisions serializable across replicas.
            self._connection.execute("BEGIN")
            return self._connection.execute(
                "SELECT meta_value FROM usage_meta "
                "WHERE meta_key = 'last_seen_epoch' FOR UPDATE"
            )

        # SQLite's "IS ?" treats NULL equality specially. Use PostgreSQL's
        # null-safe equivalent before translating DB-API placeholders.
        statement = statement.replace(
            "provider IS ?", "provider IS NOT DISTINCT FROM ?"
        )
        statement = statement.replace("?", "%s")

        normalized = " ".join(statement.split()).casefold()
        if normalized.startswith(
            "select meta_value from usage_meta where meta_key ="
        ) and "for update" not in normalized:
            statement = statement.rstrip().rstrip(";") + " FOR UPDATE"

        return self._connection.execute(statement, parameters)

    def close(self):
        self._connection.close()


class PostgresUsageGuard(SQLiteUsageGuard):
    """Shared transactional request controls for multiple app instances.

    Requires a PostgreSQL connection URL and psycopg 3. All usage events,
    denial telemetry and pseudonymous identity behavior are inherited from
    SQLiteUsageGuard; only the database connection and schema differ.
    """

    def __init__(
        self,
        database_url,
        identity_secret,
        *,
        max_users=50,
        user_turns_per_minute=5,
        user_turns_per_day=30,
        global_turns_per_minute=10,
        global_turns_per_day=100,
        provider_limits=None,
        clock=None,
    ):
        import time
        from urllib.parse import urlsplit

        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("A PostgreSQL usage database URL is required.")
        parsed = urlsplit(database_url.strip())
        if parsed.scheme not in {"postgres", "postgresql"} or not parsed.hostname:
            raise ValueError("AI_DUO_USAGE_DATABASE_URL must be a PostgreSQL URL.")
        if not isinstance(identity_secret, str) or len(identity_secret) < 32:
            raise ValueError(
                "A stable identity secret of at least 32 characters is required."
            )

        limits = (
            max_users,
            user_turns_per_minute,
            user_turns_per_day,
            global_turns_per_minute,
            global_turns_per_day,
        )
        if any(
            not isinstance(value, int) or isinstance(value, bool) or value < 1
            for value in limits
        ):
            raise ValueError("All usage limits must be positive integers.")

        self.database_url = database_url.strip()
        self.identity_secret = identity_secret.encode("utf-8")
        self.max_users = max_users
        self.user_turns_per_minute = user_turns_per_minute
        self.user_turns_per_day = user_turns_per_day
        self.global_turns_per_minute = global_turns_per_minute
        self.global_turns_per_day = global_turns_per_day
        self.clock = time.time if clock is None else clock
        self.provider_limits = dict(self.DEFAULT_PROVIDER_LIMITS)
        if provider_limits is not None:
            for provider, values in provider_limits.items():
                if provider not in self.provider_limits:
                    raise ValueError(f"Unsupported provider: {provider}")
                if (
                    not isinstance(values, (tuple, list))
                    or len(values) != 4
                    or any(
                        not isinstance(value, int)
                        or isinstance(value, bool)
                        or value < 1
                        for value in values
                    )
                ):
                    raise ValueError(
                        "Provider limits must contain four positive integers."
                    )
                self.provider_limits[provider] = tuple(values)

        self._initialize_database()

    def _connect(self):
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError(
                "PostgreSQL usage storage requires psycopg[binary]."
            ) from exc

        connection = psycopg.connect(
            self.database_url,
            autocommit=True,
            connect_timeout=10,
        )
        return _PostgresConnection(connection)

    def _initialize_database(self):
        statements = (
            """
            CREATE TABLE IF NOT EXISTS usage_users (
                user_hash TEXT PRIMARY KEY,
                created_at BIGINT NOT NULL,
                last_seen_at BIGINT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS usage_user_blocks (
                user_hash TEXT PRIMARY KEY,
                blocked_at BIGINT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS usage_events (
                event_id BIGSERIAL PRIMARY KEY,
                user_hash TEXT NOT NULL,
                event_type TEXT NOT NULL CHECK (
                    event_type IN ('chat_turn', 'provider_call')
                ),
                provider TEXT,
                created_at BIGINT NOT NULL,
                utc_day BIGINT NOT NULL,
                FOREIGN KEY (user_hash) REFERENCES usage_users(user_hash)
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_usage_events_user_minute
                ON usage_events(user_hash, event_type, provider, created_at)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_usage_events_global_minute
                ON usage_events(event_type, provider, created_at)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_usage_events_user_day
                ON usage_events(user_hash, event_type, provider, utc_day)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_usage_events_global_day
                ON usage_events(event_type, provider, utc_day)
            """,
            """
            CREATE TABLE IF NOT EXISTS usage_denials (
                denial_id BIGSERIAL PRIMARY KEY,
                user_hash TEXT NOT NULL,
                event_type TEXT NOT NULL,
                provider TEXT,
                denial_code TEXT NOT NULL,
                created_at BIGINT NOT NULL,
                attempt_count BIGINT NOT NULL DEFAULT 1
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_usage_denials_created
                ON usage_denials(created_at)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_usage_denials_user_created
                ON usage_denials(user_hash, created_at)
            """,
            """
            CREATE TABLE IF NOT EXISTS usage_meta (
                meta_key TEXT PRIMARY KEY,
                meta_value BIGINT NOT NULL
            )
            """,
            """
            INSERT INTO usage_meta(meta_key, meta_value)
            VALUES ('last_seen_epoch', 0)
            ON CONFLICT (meta_key) DO NOTHING
            """,
            """
            ALTER TABLE usage_denials
            ADD COLUMN IF NOT EXISTS attempt_count BIGINT NOT NULL DEFAULT 1
            """,
        )

        connection = self._connect()
        try:
            for statement in statements:
                connection.execute(statement)
        finally:
            connection.close()
