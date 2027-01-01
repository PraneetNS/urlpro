"""Integration test: job locking (FOR UPDATE SKIP LOCKED) and prepared statements
through a real PgBouncer transaction pooler (matching Neon's pooled endpoint).
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text

from worker.db import create_worker_engine
from worker.queue import claim_next_job


def _pooler_url() -> str:
    url = os.environ.get("POOLER_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("POOLER_DATABASE_URL not set (runs in CI against PgBouncer transaction pooler)")
    return url


def test_prepared_statements_and_job_locking_through_transaction_pooler() -> None:
    engine = create_worker_engine(_pooler_url())
    try:
        # 1) Repeated parameterized queries across concurrent threads must NEVER fail with
        #    DuplicatePreparedStatement / InvalidSqlStatementName under transaction pooling.
        def _repeat_query(worker_idx: int) -> int:
            total = 0
            for n in range(15):
                with engine.connect() as conn:
                    val = conn.execute(
                        text("SELECT :a + :b AS s"),
                        {"a": worker_idx, "b": n},
                    ).scalar_one()
                    total += int(val)
            return total

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(_repeat_query, range(4)))
        assert len(results) == 4

        # 2) Seed 10 pending jobs and claim them concurrently through the transaction pooler.
        with engine.begin() as conn:
            conn.execute(text("TRUNCATE TABLE jobs, links RESTART IDENTITY CASCADE"))
            for i in range(10):
                link_id = conn.execute(
                    text(
                        "INSERT INTO links (code, target_url, status, owner_token_hash) "
                        "VALUES (:code, :url, 'active', 'hash') RETURNING id"
                    ),
                    {"code": f"pl{i:03d}", "url": f"https://pooler.example/{i}"},
                ).scalar_one()
                conn.execute(
                    text(
                        "INSERT INTO jobs (type, link_id, status, run_at, attempts) "
                        "VALUES ('initial_snapshot', :lid, 'pending', "
                        "now() - interval '1 minute', 0)"
                    ),
                    {"lid": link_id},
                )

        def _claim_all(_idx: int) -> list[int]:
            claimed: list[int] = []
            while True:
                job = claim_next_job(engine)
                if job is None:
                    break
                claimed.append(job.id)
            return claimed

        with ThreadPoolExecutor(max_workers=4) as pool:
            claimed_lists = list(pool.map(_claim_all, range(4)))

        flat = [jid for sub in claimed_lists for jid in sub]
        assert len(flat) == 10, f"Expected 10 claimed jobs, got {len(flat)}"
        assert len(set(flat)) == 10, f"Duplicate job claim through pooler: {flat}"
    finally:
        engine.dispose()
