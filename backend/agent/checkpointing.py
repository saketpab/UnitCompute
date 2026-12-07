"""Checkpoint serialization and storage for UniCompute."""

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer


def _serializer() -> JsonPlusSerializer:
    return JsonPlusSerializer(
        allowed_msgpack_modules=[
            ('agent.models', 'AgentIntent'),
            ('agent.models', 'VMRequest'),
            ('agent.models', 'VMPlan'),
        ]
    )


def create_development_checkpointer() -> InMemorySaver:
    return InMemorySaver(serde=_serializer())


def create_postgres_checkpointer(dsn: str):
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    pool = ConnectionPool(
        dsn, min_size=0, max_size=4, timeout=5, open=False,
        kwargs={"autocommit": True, "prepare_threshold": None, "row_factory": dict_row},
    )
    pool.open()
    return pool, PostgresSaver(pool, serde=_serializer())


def main() -> None:
    import os

    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        raise SystemExit("Set DATABASE_URL to the target PostgreSQL database.")
    pool, _ = create_postgres_checkpointer(dsn)
    try:
        with pool.connection() as connection:
            connection.execute("SELECT pg_advisory_lock(hashtextextended('unitcompute-checkpoints:' || current_schema(), 0))")
            try:
                # setup must use the same session that owns the advisory lock.
                from langgraph.checkpoint.postgres import PostgresSaver
                PostgresSaver(connection, serde=_serializer()).setup()
            finally:
                connection.execute("SELECT pg_advisory_unlock(hashtextextended('unitcompute-checkpoints:' || current_schema(), 0))")
    finally:
        pool.close()
    print("Checkpoint tables ready.")


if __name__ == "__main__":
    main()
