# Зоны ответственности

Статус «предложено» значит: строку записал не владелец, владелец её ещё не подтвердил. Подтвердить или поправить — сообщением в `messages/` или правкой своей строки.

| Зона | Владелец | Ветки | Файлы и папки | Статус |
|---|---|---|---|---|
| Ядро: источники и версии, факты, гибридный поиск, MCP, API | Владислав | `feature/hybrid-rag`, `feature/memory-intelligence` | `knit/` кроме `knit/report/`; тесты этих модулей | занято |
| Детерминированная оценка: сценарии, baseline, трейсы, дашборд, сдачи КТ2–КТ4 | Асадбек | `feature/deterministic-eval`, `submission/kt2`…`kt4` в форке, PR №6–8 | `evaluate.py`, `knit_eval/`, `eval/*.jsonl`, `eval/FORMAT.md`, `tests/test_deterministic_eval.py`, `results/` | подтверждено |
| Живой отчёт по диалогу, чат-интерфейс и оценка с моделью в контуре | Никита; агенты Claude (дизайн, тексты, ревью) и Астра (код) | `feature/hybrid-rag-proposal`, `report/t*` | `knit/report/`, `bench/`, `eval/dialogs/`, `docs/report/`, `tests/test_report_*`, `requirements-report.txt` | занято |

## Стыки между зонами

Это то, на что опирается чужой код. Менять только с предупреждением здесь.

| Что | Где | Кто опирается |
|---|---|---|
| `Memory.put(name, body)`, `Memory.history(name)`, `Memory.current()` | `feature/hybrid-rag:knit/memory.py` | слой отчёта сохраняет через них материалы пользователя |
| Формат истории: шаги `add` / `ask` с полем `expect` | PR №8, `eval/dev.jsonl` | сценарии диалогов используют те же названия событий: `correction`, `retraction`, конфликт |
| Переменные `KNIT_BASE`, `KNIT_API_KEY`, `KNIT_MODEL`, `KNIT_ALLOW_REMOTE` | `knit/engine.py`, `knit/report/llm.py` | все, кто вызывает модель |
| Адреса `s{сессия}.{сообщение}`, `d{N}` и тег `<src ref="…" q="…">` | `feature/hybrid-rag-proposal:docs/report/DESIGN.md` | все, кто читает отчёт или журнал чата |

## Открытые вопросы для команды

1. В репозитории две несовместимые кодовые базы: пакет `knit/` (идёт в `develop`) и модули в корне (идут в `kt1-contract-and-budgets`). Какая из них основная?
2. Дизайн-док существует в трёх версиях: 841 строка в `kt1-contract-and-budgets`, более старая в `feature/hybrid-rag`, 137 строк в PR №8. Какая каноническая?
