# SPDX-License-Identifier: AGPL-3.0-only
"""Explicit per-notebook aliases. Original facts and quotations are immutable."""
import re
from .consolidation import normalize


def value_key(value):
    text = normalize(value)
    return re.sub(r"(?<=\d) +%", "%", re.sub(r"(?<=\d),(?=\d)", ".", text))


def field(text):
    if not isinstance(text, str) or not text.strip() or not text.isprintable() or len(text) > 120:
        raise ValueError("invalid name or mention")
    return text.strip()


class AliasView:
    def alias_history(self):
        if not self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='alias_events'"
        ).fetchone():
            return []
        rows = self.db.execute("""
            SELECT id, alias, canonical, action, reason, recorded
            FROM alias_events WHERE book=? ORDER BY id
        """, (self.book,))
        return [dict(id=i, alias=a, canonical=c, action=op, reason=r, recorded=t)
                for i, a, c, op, r, t in rows]

    def aliases(self):
        active = {}
        for e in self.alias_history():
            if e["action"] == "add":
                active[e["alias"]] = e["canonical"]
            else:
                active.pop(e["alias"], None)
        return active

    def canonical(self, subject):
        name = subject.strip().casefold()
        return self.aliases().get(name, name)

    def variants(self, subject):
        root = self.canonical(subject)
        return [root] + sorted(a for a, c in self.aliases().items() if c == root)

    def subjects(self):
        names = {}
        for subject, key in self.groups():
            names.setdefault(subject, []).append(key)
        for root in self.aliases().values():
            names.setdefault(root, [])
        return [dict(subject=s, aliases=self.variants(s)[1:], keys=sorted(names[s]))
                for s in sorted(names)]


class AliasWriter:
    def add_alias(self, alias, canonical, reason):
        return self._alias_event(field(alias).casefold(), field(canonical).casefold(), reason)

    def remove_alias(self, alias, reason):
        return self._alias_event(field(alias).casefold(), None, reason)

    def _alias_event(self, alias, target, reason):
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason required")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            active = self.aliases()
            if target is None:
                if alias not in active:
                    raise ValueError("unknown alias")
                target, action = active[alias], "remove"
            else:
                if alias == target or alias in active or target in active or alias in active.values():
                    raise ValueError("use a distinct alias and a canonical root")
                action = "add"
            return self.db.execute("""
                INSERT INTO alias_events(book,alias,canonical,action,reason)
                VALUES(?,?,?,?,?)
            """, (self.book, alias, target, action, reason.strip())).lastrowid
