# Локальный API Knit

Один процесс обслуживает один блокнот. Запускайте только на доверенной машине
на адресе 127.0.0.1. У сервиса нет авторизации. Любой локальный процесс
может читать данные и менять решения. Запросы с заголовком Origin блокируются.
Отключите журнал адресов запросов, чтобы параметры поиска не попадали в логи.

```bash
python -m pip install -r requirements-api.txt
KNIT_DB=knit.sqlite KNIT_BOOK=demo python -m uvicorn knit.api:app --host 127.0.0.1 --port 8770 --no-access-log
```

Используйте файловую SQLite. Каждая операция открывает и закрывает собственное
соединение. Другому блокноту назначьте другой порт и KNIT_BOOK.

## Пример

```bash
url=http://127.0.0.1:8770
curl -fsS "$url/health"
curl -fsS -X PUT "$url/v1/sources" -H 'Content-Type: application/json' -d '{"name":"library","body":"Срок выдачи 14 дней"}'
curl -fsS "$url/v1/history?name=library"
curl -fsS "$url/v1/citation?name=library&version=1&line=1"
curl -fsS "$url/v1/facts" -H 'Content-Type: application/json' -d '{"source":"library","version":1,"line":1,"subject":"Срок","key":"выдача","value":"14 дней","day":"2026-01-10","confidence":0.9}'
curl -fsS "$url/v1/search" -H 'Content-Type: application/json' -d '{"question":"Срок выдачи","top_k":5,"char_budget":4000}'
```

## Контракт

- GET /openapi.json возвращает схему. GET /health проверяет доступность процесса.
- PUT /v1/sources вызывает Memory.put. Повтор текущего текста сохраняет номер версии.
- GET /v1/sources отдаёт текущие тексты по имени. GET /v1/history принимает name и отдаёт версии по возрастанию.
- GET /v1/citation принимает name, version и line. Номера начинаются с единицы. Включает исторические источники.
- POST /v1/facts подтверждает факт с точной ссылкой на текущую версию. GET /v1/facts принимает subject и key и возвращает состояние с цитатами.
- POST /v1/facts/{fid}/choose принимает JSON с непустым reason. POST /v1/facts/{fid}/retract возвращает changed. Повторный отзыв возвращает false.
- POST /v1/search использует MemoryContext и BM25 без вызова модели. Отозванные подтверждения и спорные строки фильтруются согласно политике ядра. Сырые строки без подтверждений возможны. Лимит символов действует на поле text.
- Коды ошибок включают 404 для отсутствующей ссылки, 409 для несовместимого состояния, 422 для неверной формы запроса и 503 для недоступной базы.

Проверка из корня проекта через `python -m unittest discover -s tests -p test_core_api.py`.
