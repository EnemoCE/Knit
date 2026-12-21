# Чат Knit
Из корня репозитория в Python 3.10–3.13 выполните `python3 -m venv .venv && source .venv/bin/activate`.
Установите зависимости командой `python -m pip install -r requirements-report.txt`.
Если файла `.env` ещё нет, скопируйте `.env.example` в `.env` и заполните `KNIT_API_KEY`. Проверьте `KNIT_BASE` и `KNIT_MODEL`.
Запустите `mkdir -p runs && CHAINLIT_APP_ROOT=runs chainlit run knit/report/app.py --host 127.0.0.1` и откройте http://127.0.0.1:8000.
Напишите сообщение для новой сессии или выберите прежнюю по номеру. Для смены сессии нажмите «Новый чат» или обновите страницу.
К сообщению можно приложить файлы .txt и .md в UTF-8. История текущей сессии вместе с вложениями отправляется модели.
Журнал хранится локально в открытом виде. Путь задаёт `KNIT_DB` (по умолчанию `runs/knit.sqlite`), тетрадь — `KNIT_BOOK` (`default`).
