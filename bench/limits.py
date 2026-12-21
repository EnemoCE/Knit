# SPDX-License-Identifier: AGPL-3.0-only
"""MiMo calibration only. Rates and context from https://aitunnel.ru/models/mimo-v2-6-pro."""
import json
import os
from decimal import Decimal

JUDGE = "deepseek-v4-pro-0813"
# Ceiling across routes at https://aitunnel.ru/models/deepseek-v4-pro-0813
JUDGE_INPUT = Decimal("0.000264")
JUDGE_OUTPUT = Decimal("0.000860")
CONTEXT = 1_048_576
OUTPUT = 131_072
INPUT_RATE = Decimal("0.000087")
OUTPUT_RATE = Decimal("0.000174")


class StopRun(RuntimeError):
    pass


def missing_reserve(folder):
    """Manual upper bounds for calls whose journal commit itself failed."""
    path = folder / "missing-calls.json"
    if not path.exists():
        return []
    entries = json.loads(path.read_text(encoding="utf-8"))
    result = []
    for item in entries:
        amount = Decimal(str(item["reserve_rub"]))
        if not amount.is_finite() or amount <= 0 or not item["reason"].strip():
            raise StopRun("Проверьте резерв в missing-calls.json")
        result.append((amount, item["reason"]))
    return result


def unknown_reserve(db):
    # A transport failure can hide the provider's final usage. Charge its full
    # conservative reservation against the limit, separately from known costs.
    total = Decimal(0)
    names = {row[1] for row in db.execute("PRAGMA table_info(model_calls)")}
    field = "model" if "model" in names else "'mimo-v2.6-pro'"
    for raw, limit, error, model in db.execute(
            f"SELECT request,max_tokens,error,{field} FROM model_calls WHERE cost_rub IS NULL"):
        if not limit or not error:
            raise StopRun("Нет цены завершённого вызова")
        inp, out = (INPUT_RATE, OUTPUT_RATE) if model == "mimo-v2.6-pro" else (JUDGE_INPUT, JUDGE_OUTPUT)
        total += (len(raw.encode())+4096)*inp + limit*out + Decimal("0.10")
    return total


def spent(db):
    amounts = db.execute("SELECT cost_rub FROM model_calls")
    total = Decimal(0)
    for value, in amounts:
        if value is None:
            continue
        total += Decimal(str(value))
    return total


class Budget:
    """Reserve even for a cache miss. Never rely on cached input for admission."""
    def __init__(self, db, maximum, tokenizer=None):
        self.db = db
        self.maximum = Decimal(str(maximum))
        self.tokenizer = tokenizer
        if not self.maximum.is_finite() or self.maximum <= 0:
            raise ValueError("Лимит калибровки должен быть положительным")

    def __call__(self, messages, params):
        if os.environ.get("KNIT_MODEL") != "mimo-v2.6-pro":
            raise StopRun("Тариф проверен только для mimo-v2.6-pro")
        raw = json.dumps([messages, params], ensure_ascii=False)
        # Allow for the chat template, tool definitions and tokenizer differences.
        tokens = (int(1.15 * len(self.tokenizer.encode(raw, add_special_tokens=False).ids))
                  if self.tokenizer else len(raw.encode())) + 2048
        output = int(os.getenv("KNIT_MAX_TOKENS", OUTPUT))
        reserve = tokens * INPUT_RATE + output * OUTPUT_RATE + Decimal("0.10")
        if spent(self.db) + unknown_reserve(self.db) + reserve > self.maximum:
            raise StopRun(f"Недостаточно бюджета для следующего вызова с резервом {reserve:.2f} ₽")
