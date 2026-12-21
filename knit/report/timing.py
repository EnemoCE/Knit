# SPDX-License-Identifier: AGPL-3.0-only
"""Report the last attempt separately from the version that is still on screen."""

_CONNECTION = {"OpenAIConnectionError", "APIConnectionError", "ConnectError", "ReadError"}
_FAILURES = {
    "timeout": "Время обновления истекло.",
    "budget": "Редактор исчерпал число запросов.",
    "length": "Модель оборвала ответ из-за ограничения длины.",
    "refusal": "Модель отказалась выполнить запрос.",
    "rejected": "Не удалось проверить правки редактора.",
    "error": "Не удалось обновить отчёт.",
}


def duration(ms):
    if ms is None or ms <= 0:
        return ""
    if ms < 1000:
        return "менее секунды"
    minutes, seconds = divmod(round(ms / 1000), 60)
    hours, minutes = divmod(minutes, 60)
    prefix = f"{hours} ч {minutes:02} мин " if hours else (f"{minutes} мин " if minutes else "")
    return f"{prefix}{seconds} с"


def status(store, latest, state, repeat):
    key = getattr(store, "report_id", store.book)
    saved = store.db.execute("SELECT elapsed_ms FROM report_versions WHERE book=? AND number=?",
                             (key, latest)).fetchone()
    result = dict(saved=duration(saved[0]) if saved else "", attempt="", elapsed_ms=None, stage="")
    if state in ("idle", "interrupted") or (repeat["active"] and state != "running"):
        return result
    row = store.db.execute("""SELECT operation, elapsed_ms,
                      (julianday('now')-julianday(created))*86400000
                      FROM editor_runs WHERE book=? ORDER BY rowid DESC LIMIT 1""", (key,)).fetchone()
    if not row:
        return result
    operation, elapsed, since = row
    if state == "ok":
        return result
    calls = store.db.execute("""SELECT error FROM model_calls
              WHERE book=? AND parent_id=? AND caller='editor' ORDER BY rowid""",
              (store.book, operation)).fetchall()
    error = calls[-1][0] if calls else None
    if state == "running":
        result.update(elapsed_ms=max(0, int(since or 0)),
                      stage="Повтор после сбоя связи" if error in _CONNECTION else
                      f"Ждём ответ модели · запрос {len(calls)+1}")
        return result
    result["attempt"] = duration(elapsed)
    if state == "unchanged":
        result["stage"] = "Без изменений"
        return result
    if error in _CONNECTION:
        reason = "Нет связи с моделью."
        if len(calls) >= 2 and calls[-2][0] in _CONNECTION:
            reason += " Повторный запрос тоже не прошёл."
    elif error == "cancelled" and state != "timeout":
        reason = "Обновление остановлено."
    else:
        reason = repeat["error"] or _FAILURES.get(state, "")
    if reason:
        repeat["error"] = reason + (f" Версия {latest} сохранена." if latest else "")
    return result
