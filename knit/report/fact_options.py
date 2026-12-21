# SPDX-License-Identifier: AGPL-3.0-only
"""Explicit opt-in per notebook. Failure of an auxiliary pass cannot roll back a publication."""
import logging


def enabled(store):
    store.db.execute("CREATE TABLE IF NOT EXISTS fact_books(book TEXT PRIMARY KEY)")
    return bool(store.db.execute("SELECT 1 FROM fact_books WHERE book=?", (store.book,)).fetchone())


def configure(store, on):
    enabled(store)
    with store.db:
        store.db.execute("INSERT OR IGNORE INTO fact_books VALUES(?)" if on
                         else "DELETE FROM fact_books WHERE book=?", (store.book,))


async def after_publish(store, client, version):
    if not version:
        return
    try:
        if enabled(store):
            from . import facts_run
            await facts_run.run(store, client, version, enabled=True)
    except Exception as exc:
        logging.getLogger(__name__).warning("Сбой учёта фактов (%s)", type(exc).__name__)
