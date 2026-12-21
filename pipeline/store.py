import os
from datetime import date

from dotenv import load_dotenv
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

load_dotenv()

ON_VERCEL = bool(os.getenv("VERCEL"))  # many short-lived copies share the pooler's 15 connections: keep few

pool = ConnectionPool(
    os.getenv("DATABASE_URL", ""),
    min_size=0 if ON_VERCEL else 1,
    max_size=int(os.getenv("DB_POOL_SIZE", "2" if ON_VERCEL else "4")),
    kwargs={"row_factory": dict_row, "prepare_threshold": None, "connect_timeout": 10},
    check=ConnectionPool.check_connection,  # the database drops idle connections: test one before using it
    max_idle=60 if ON_VERCEL else 300,
    open=False,
)


def connection(timeout=None):
    """Borrow a connection, opening the pool on first use so importing this module never touches the network."""
    if pool.closed:
        if not os.getenv("DATABASE_URL"):
            raise RuntimeError("DATABASE_URL is not set")
        pool.open()
    return pool.connection(timeout=timeout)


def vector(values):
    return "[" + ",".join(map(str, values)) + "]"


def search(query, embedding, as_of=None, k=12):
    with connection() as conn:
        return conn.execute(
            "select * from hybrid_search(%s, %s::vector, %s, %s)",
            (query, vector(embedding), as_of or date.today(), k),
        ).fetchall()


def sources():
    with connection() as conn:
        return conn.execute(
            """select source, title, count(*) as chunks,
                      count(*) filter (where effective_to is null) as current,
                      min(effective_from) as effective_from
               from chunks group by source, title order by chunks desc"""
        ).fetchall()


def ping():
    with connection(timeout=10) as conn:  # answer before the uptime monitor gives up at 30 s
        conn.execute("select 1")
