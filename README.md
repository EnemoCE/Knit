# Knit (Knowledge Integrator)

A long-lived research agent with a working notebook (Topic 14).

## Description

Knit is an LLM agent that helps conduct research across multiple sessions: it collects materials, extracts claims with sources and dates, and maintains an up-to-date summary of the topic.

The working notebook is organized into several layers: source excerpts, linked claims, and current conclusions. When new materials arrive, the agent flags contradictions and updates its conclusions while preserving a history of changes. It answers questions using sources and reveals the original excerpts when needed.

Quality is evaluated on research histories with known facts, corrections, and contradictions. Correctness, freshness, cost, and latency are measured against simple note-taking approaches.

## Запуск пилота

Для тетради, baseline и тестов достаточно Python 3.10+.

```powershell
python -X utf8 demo.py
python -X utf8 evaluate.py
python -X utf8 -m unittest -v
```

`demo.py` показывает ответы по одной тетради в разные даты и после поступления противоречивого источника. `evaluate.py` проверяет 33 запроса у обоих методов, сохраняет результаты трёх повторов и автоматически воспроизводит все трейсы. [Отчёт](results/kt4/report.md) · [Дашборд](results/kt4/dashboard.html) · [Дизайн-док](docs/design_doc.md) · [Сценарий защиты](docs/defense.md).

### Своя тетрадь

Сохрани источник как `source.json` в UTF-8. У каждого источника свой ID, тема, автор, текст и фрагмент, где встречается значение.

```json
{
  "id": "notice-01",
  "topic": "срок выдачи",
  "issuer": "Библиотека",
  "published": "2026-09-10",
  "text": "Срок выдачи книги составляет 14 дней.",
  "quote": "Срок выдачи книги составляет 14 дней.",
  "value": "14 дней"
}
```

```powershell
python -X utf8 main.py add source.json --seen 2026-09-10 --request import-01
python -X utf8 main.py ask "Какой срок выдачи?" --history
python -X utf8 main.py --mode baseline ask "Какой срок выдачи?"
```

Для исправления добавь в новый источник поля `"kind": "correction"` и `"target": "notice-01"`. Тема, область и автор должны совпадать. Используй `--as-of ГГГГ-ММ-ДД`, чтобы открыть состояние на прошедшую дату. Для перефразированного вопроса можно явно указать `--topic "срок выдачи"`. Файл тетради создаётся в `.knit/notebook.sqlite3`, каталог и тетрадь можно выбрать через глобальные параметры `--db` и `--book`.

### Извлечение локальной LLM

Режим `propose` готовит JSON из исходного текста. Для записи его нужно проверить и передать в `add`. Для этого режима нужны зависимости из `requirements-model.txt` и папка с локальными весами в формате Transformers. Вариант с локальным OpenAI-совместимым сервером задаётся через `--endpoint`.

```powershell
python -X utf8 main.py propose source.txt --topic "срок выдачи" --issuer "Библиотека" --source-id notice-01 --model-dir C:/models/qwen2.5-0.5b > source.json
python -X utf8 demo.py --model-dir C:/models/qwen2.5-0.5b --out .knit/model-demo
```

В локальном прогоне использована [Qwen2.5-0.5B-Instruct](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct) с ревизией `7ae557604adf67be50417f59c2c2f167def9a775`. [Результаты извлечения](results/kt3/model.json).

### Трейсы и проверка ограничений

```powershell
python -X utf8 evaluate.py --split check --out .knit/check-run
python -X utf8 main.py replay results/kt4/traces.jsonl
```

Параметр `--trace` у основных команд включает сохранение входов и выходов в локальный JSONL. В этом файле могут оказаться пользовательские документы. Для публикации подходят приложенные синтетические трейсы.

## Licensing

Knit follows an open-core model, with genuinely open-source components.

| Component | License |
| --- | --- |
| `.warch` specification | [CC0-1.0](LICENSES/CC0-1.0.txt) |
| SDK, CLI, MCP client, PageSpec types, and reference domain packs | [Apache-2.0](LICENSES/Apache-2.0.txt) |
| Fully functional single-user / self-hosted server | [AGPL-3.0-only](LICENSES/AGPL-3.0-only.txt) |
| Hosted multi-tenant cloud, billing, managed connectors, collaboration, and premium research engine | Proprietary; distributed separately |
| Knit name and logo | Separate [trademark policy](TRADEMARKS.md) |

Apache-2.0 for the SDK reduces integration friction. AGPL-3.0 for the server enables self-hosting and requires operators of modified versions to offer the corresponding source code to users who interact with those versions over a network. Commercial hosting is allowed under the license.

Commercial server licenses may be offered in the future to enterprise partners that need an alternative to AGPL, subject to the necessary rights from copyright holders.

The prototype CLI uses Apache-2.0. The notebook and agent modules use AGPL-3.0-only. See [LICENSE.md](LICENSE.md) for the scope of each license.
