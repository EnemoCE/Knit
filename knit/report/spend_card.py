# SPDX-License-Identifier: AGPL-3.0-only
"""Read-only spending dialog body for the public totals returned by spend.card."""
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
from html import escape


def _amount(value):
    if not isinstance(value, (int, float, Decimal)) or isinstance(value, bool):
        return None
    number = Decimal(str(value))
    return number if number.is_finite() else None


def _money(amount, *, upper=False, compact=False):
    if amount is None:
        return "—"
    if 0 < amount < Decimal("0.01") and not upper:
        return "&lt; 0,01 ₽"
    rounded = amount.quantize(Decimal("0.01"), rounding=ROUND_CEILING if upper else ROUND_HALF_UP)
    text = f"{rounded:,.2f}".replace(",", " ").replace(".", ",")
    return (text.removesuffix(",00") if compact else text) + " ₽"


def _line(label, amount, children="", *, main=False):
    amount = _amount(amount)
    if not main and (amount is None or amount <= 0):
        return ""
    tag = "summary" if children else "div"
    line = f'<{tag} class="cost-line">{escape(str(label))}<span>{_money(amount)}</span></{tag}>'
    return f"<details>{line}{children}</details>" if children else line


def card(totals):
    """Render a fragment for #knit-costs. Search is a subset of conversations and chat."""
    total = _amount(totals.get("total"))
    conversations = _amount(totals.get("conversations")) or 0
    search = _amount(totals.get("search")) or 0
    dialog = ""
    if search > 0:
        dialog = _line("ответы и названия", conversations - search) + _line("поиск", search)
    stages = "".join(_line(label, cost) for label, cost in totals.get("stages", {}).items())
    reports = _amount(totals.get("reports")) or 0
    facts = _amount(totals.get("facts")) or 0
    detail = _line("редактор", reports - facts) + _line("факты", facts) if facts else ""
    breakdown = (_line("разговоры", conversations, dialog)
                 + _line("отчёты", reports, detail)
                 + _line("проверки качества", totals.get("tests"), stages))
    chat = totals.get("chat") or {}
    current = (_line("ответы", chat.get("assistant")) + _line("поиск", chat.get("search"))
               + _line("отчёт", chat.get("editor")) + _line("факты", chat.get("facts"))
               + _line("название", chat.get("title")))
    html = (_line("Потрачено всего", total, breakdown, main=True)
            + _line("Этот чат", chat.get("chat"), current, main=True)
            + _line("На счёте осталось", totals.get("balance"), main=True))
    extra = _amount(totals.get("extra"))
    if extra and extra > 0:
        html += f"<p>возможно, списано ещё до {_money(extra, upper=True)}</p>"
    limit = _amount(totals.get("limit"))
    if limit and limit > 0 and total is not None and 2 * total >= limit:
        html += f"<p>использовано {int(100 * total / limit)} % предела в {_money(limit, compact=True)}</p>"
    return html
