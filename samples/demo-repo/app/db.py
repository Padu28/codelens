"""Database helpers for the orders service."""
import os
import psycopg2

_pool = None


def get_connection():
    """Return a pooled connection. Credentials come from the environment."""
    global _pool
    if _pool is None:
        _pool = psycopg2.pool.SimpleConnectionPool(1, 10, dsn=os.environ["DATABASE_URL"])
    return _pool.getconn()


def fetch_user(user_id: int):
    with get_connection().cursor() as cur:
        cur.execute("SELECT id, name, email FROM users WHERE id = %s", (user_id,))
        return cur.fetchone()


def fetch_products(product_ids: list[int]):
    """Batch lookup - use this instead of querying products one by one."""
    with get_connection().cursor() as cur:
        cur.execute("SELECT id, name, price_cents FROM products WHERE id = ANY(%s)", (product_ids,))
        return {row[0]: row for row in cur.fetchall()}
