# SPDX-License-Identifier: AGPL-3.0-only
"""Each account owns one journal. Overrides are stored as whole kopecks."""
from decimal import Decimal
import os
import re

from .origin import public


def parse(raw):
    value = raw.strip().replace(",", ".")
    if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,2})?", value):
        raise ValueError("Укажите сумму в рублях с точностью до копейки")
    return int(Decimal(value) * 100)


def default():
    raw = os.getenv("KNIT_USER_BUDGET_RUB")
    if raw is not None:
        return parse(raw)
    return 30000 if public() else None


def rubles(override):
    amount = override if override is not None else default()
    return None if amount is None else Decimal(amount) / 100
