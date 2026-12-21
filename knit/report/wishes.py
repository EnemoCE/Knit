# SPDX-License-Identifier: AGPL-3.0-only
"""General writing preferences and per-report overrides. A book has one live report."""
def _scope(store, general):
    store.db.execute("CREATE TABLE IF NOT EXISTS report_wishes(scope TEXT PRIMARY KEY, body TEXT NOT NULL)")
    return "global" if general else "book:" + store.book


def read(store, *, general=False):
    key = _scope(store,general)
    row = store.db.execute("SELECT body FROM report_wishes WHERE scope=?", (key,)).fetchone()
    return row[0] if row else ""


def save(store, text, *, general=False):
    key = _scope(store,general)
    with store.db:
        store.db.execute("INSERT OR REPLACE INTO report_wishes VALUES(?,?)",(key,text.strip()))


def combined(store):
    general, local = read(store,general=True), read(store)
    return "\n".join(line for line in (f"Ко всем отчётам: {general}" if general else "",
                                     f"К этому отчёту: {local}" if local else "") if line)
