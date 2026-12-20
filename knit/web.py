# SPDX-License-Identifier: AGPL-3.0-only
"""Задача 14 «Веб-интерфейс»: сервер только на стандартной библиотеке.

python -m knit.web поднимает HTTP-сервер на 127.0.0.1:8765 и использует
отдельную demo-БД (по умолчанию knit-web.sqlite, тетрадь web-demo).
Страница на русском: загрузка текста Markdown по имени файла (имя без
путей), поле вопроса и цитаты режима system с версиями и статусом.
Весь пользовательский ввод экранируется; POST защищён токеном и проверкой
заголовка Host; размер тела ограничен 256 КБ. При импорте модуля сервер
не запускается — только через main().
"""
import argparse
import hmac
import secrets
import sqlite3
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from .memory import Memory
from .search import answer

HOST = "127.0.0.1"
PORT = 8765
BOOK = "web-demo"
DB_NAME = "knit-web.sqlite"
MAX_BODY = 256 * 1024  # 256 КБ на тело POST
MAX_NAME = 200
MAX_QUESTION = 2000
STATUS_RU = {"found": "найден ответ",
             "insufficient_evidence": "недостаточно данных"}


class WebError(Exception):
    """Ошибка ввода с HTTP-статусом; показывается на странице."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def check_name(name):
    """Имя файла без путей: только само имя, без разделителей и «..».

    Любой «/» или «\\» в имени — это путь, поэтому такие имена отклоняются,
    даже если слши — часть HTML-тега (например, «</script>.md»).
    """
    name = name.strip() if isinstance(name, str) else ""
    if not name or len(name) > MAX_NAME:
        raise WebError(400, f"нужно имя файла длиной 1..{MAX_NAME}")
    if any(ch in name for ch in "/\\") or ".." in name:
        raise WebError(400, "имя файла должно быть без пути")
    if any(ord(ch) < 32 for ch in name):
        raise WebError(400, "имя файла содержит управляющие символы")
    return name


class WebApp:
    """Логика приложения без привязки к сокету: тестируется напрямую.

    process(headers, body) проверяет POST (Host, Content-Length, лимит,
    токен, поля) и возвращает данные для страницы результата; render_page
    строит HTML на русском, экранируя всё пользовательское.
    """

    def __init__(self, db, book=BOOK, host=HOST, port=PORT, token=None):
        self.db = db
        self.book = book
        self.host = host
        self.port = port
        self.token = token if token is not None else secrets.token_hex(16)
        self.allowed_hosts = self._hosts(host, port)

    @staticmethod
    def _hosts(host, port):
        """Host, который считается своим: заданный и localhost-варианты."""
        names = {host, "127.0.0.1", "localhost"}
        allowed = {f"{name}:{port}" for name in names}
        if host in ("0.0.0.0", "::", "*"):
            allowed.add(f"[::1]:{port}")
        return allowed

    def process(self, headers, body):
        """Проверить POST и вернуть данные результата или raise WebError."""
        if (headers.get("Host") or "") not in self.allowed_hosts:
            raise WebError(403, "недопустимый заголовок Host")
        try:
            declared = int(headers.get("Content-Length"))
        except (TypeError, ValueError):
            raise WebError(411, "нужен заголовок Content-Length") from None
        if declared < 0 or declared > MAX_BODY:
            raise WebError(413, f"тело больше {MAX_BODY} байт")
        if len(body) > MAX_BODY:
            raise WebError(413, f"тело больше {MAX_BODY} байт")
        if len(body) != declared:
            raise WebError(400, "Content-Length не совпадает с телом")
        try:
            text_body = bytes(body).decode("utf-8")
        except UnicodeDecodeError:
            raise WebError(400, "тело должно быть в UTF-8") from None
        fields = {key: values[-1] for key, values
                  in parse_qs(text_body).items()}
        token = headers.get("X-Knit-Token") or fields.get("token", "")
        if not hmac.compare_digest(str(token).encode("utf-8"),
                                   self.token.encode("utf-8")):
            raise WebError(403, "неверный токен")
        action = fields.get("action", "save")
        if action not in ("ask", "save"):
            raise WebError(400, "неизвестное действие")
        question = fields.get("question", "").strip()
        if not question or len(question) > MAX_QUESTION:
            raise WebError(400,
                           f"нужен вопрос длиной 1..{MAX_QUESTION} символов")
        if action == "ask":
            if set(fields) - {"action", "token", "question"}:
                raise WebError(400, "лишние поля для поиска")
            try:
                from pathlib import Path
                db = self.db if Path(self.db).is_file() else ":memory:"
                memory = Memory(db, self.book)
                try:
                    result = answer(memory, question, mode="system")
                finally:
                    memory.close()
            except sqlite3.Error:
                raise WebError(500, "ошибка хранилища") from None
            return {"action": "ask", "question": question, **result}
        name = check_name(fields.get("name", ""))
        text = fields.get("text", "")
        if not text.strip():
            raise WebError(400, "нужен текст Markdown")
        try:
            memory = Memory(self.db, self.book)
        except sqlite3.Error:
            raise WebError(500, "ошибка хранилища") from None
        try:
            version = memory.put(name, text)
            result = answer(memory, question, mode="system", limit=3)
        except sqlite3.Error:
            raise WebError(500, "ошибка хранилища") from None
        finally:
            memory.close()
        return {"name": name, "version": version, "question": question,
                "text": text, **result}

    def render_page(self, result=None, error=None):
        """Страница на русском; весь ввод экранируется html.escape."""
        out = [
            "<!doctype html>",
            '<html lang="ru"><head><meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            "<title>Knit — веб-интерфейс</title>",
            "<style>body{font-family:system-ui,sans-serif;margin:2rem auto;"
            "max-width:44rem;line-height:1.5}label{display:block;margin:.75rem 0}"
            "textarea,input[type=text]{width:100%;box-sizing:border-box}"
            ".error{color:#b00020;font-weight:600}.status{font-weight:600}"
            "blockquote{margin:.5rem 0;padding:.5rem .75rem;"
            "border-left:3px solid #888;background:#f6f6f6}</style>",
            "</head><body>",
            "<h1>Knit: веб-интерфейс</h1>",
            f"<p>Отдельная demo-БД: <code>{escape(str(self.db))}</code>, "
            f"тетрадь <code>{escape(self.book)}</code>.</p>",
        ]
        out.append(
            '<h2>Поиск BM25 без LLM</h2>'
            '<form method="post" action="/">'
            '<input type="hidden" name="action" value="ask">'
            f'<input type="hidden" name="token" value="{escape(self.token)}">'
            f'<label>Вопрос по тетради <input type="text" name="question" '
            f'maxlength="{MAX_QUESTION}" required></label>'
            '<button type="submit">Найти в сохранённых документах</button></form>'
            '<h2>Добавить или обновить документ</h2>')
        if error:
            out.append(f'<p class="error" role="alert">{escape(error)}</p>')
        out.append(
            '<form method="post" action="/">'
            f'<label>Имя файла (без путей): <input type="text" name="name" '
            f'maxlength="{MAX_NAME}" required></label>'
            '<label>Текст Markdown: <textarea name="text" rows="10" '
            'placeholder="например: отки имеют много перепонок"></textarea>'
            "</label>"
            f'<label>Вопрос: <input type="text" name="question" '
            f'maxlength="{MAX_QUESTION}" required></label>'
            f'<input type="hidden" name="token" value="{escape(self.token)}">'
            '<button type="submit">Сохранить и найти</button>'
            "</form>")
        if result is not None:
            out.extend(self._render_result(result))
        out.append("</body></html>")
        return "".join(out) + "\n"

    def _render_result(self, result):
        status = str(result.get("status", ""))
        label = STATUS_RU.get(status, status)
        out = [
            "<h2>Результат</h2>",
        ]
        if result.get("action") != "ask":
            out.append(
                f"<p>Сохранено: <strong>{escape(str(result['name']))}</strong>, "
            f"версия {result['version']}.</p>"
                f"<p>Текст Markdown: <code>"
            f"{escape(str(result.get('text', '')))}</code></p>")
        out += [
            f"<p>Вопрос: {escape(str(result.get('question', '')))}</p>",
            f'<p class="status">Статус: {escape(label)}</p>',
            f"<p>Ответ: {escape(str(result.get('answer', '')))}</p>",
        ]
        citations = result.get("citations") or []
        if citations:
            out.append("<h3>Цитаты (system)</h3><ul>")
            for citation in citations:
                out.append(
                    f"<li><blockquote>"
                    f"{escape(str(citation.get('quote', '')))}</blockquote>"
                    f"<p>источник: "
                    f"{escape(str(citation.get('source', '')))}, "
                    f"версия {citation.get('version', '?')}, "
                    f"строка {citation.get('line', '?')}, "
                    f"совпадений: {citation.get('matches', 0)}</p></li>")
            out.append("</ul>")
        else:
            out.append("<p>Цитат нет.</p>")
        return out


class _Handler(BaseHTTPRequestHandler):
    """Тонкий HTTP-слой: вся логика — в WebApp."""

    app = None  # проставляется в make_server
    server_version = "KnitWeb/1.0"
    sys_version = ""

    def log_message(self, format, *args):
        """Тишина: вывод запросов не нужен."""

    def do_GET(self):
        self._send(200, self.app.render_page())

    def do_POST(self):
        if self.path.split("?", 1)[0] not in ("/", ""):
            self._send(404, self.app.render_page(error="нет такой страницы"))
            return
        try:
            result = self.app.process(self.headers, self._read_body())
            self._send(200, self.app.render_page(result=result))
        except WebError as exc:
            self._send(exc.status, self.app.render_page(error=exc.message))

    def _read_body(self):
        try:
            declared = int(self.headers.get("Content-Length"))
        except (TypeError, ValueError):
            declared = 0
        if declared < 0:
            return b""
        # Читаем не больше лимита + 1, чтобы отклонить переполнение.
        return self.rfile.read(min(declared, MAX_BODY + 1))

    def _send(self, status, page):
        data = page.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


def make_server(app):
    """HTTP-сервер, привязанный к приложению app. Не запускается сам."""
    handler = type("BoundHandler", (_Handler,), {"app": app})
    return ThreadingHTTPServer((app.host, app.port), handler)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="python -m knit.web",
        description="Веб-интерфейс Knit: загрузка Markdown и поиск (system).")
    parser.add_argument("--db", default=DB_NAME, help="путь к demo-БД")
    parser.add_argument("--host", default=HOST)
    parser.add_argument("--port", default=PORT, type=int)
    args = parser.parse_args(argv)
    app = WebApp(args.db, host=args.host, port=args.port)
    server = make_server(app)
    host, port = server.server_address[:2]
    print(f"Knit web: http://{host}:{port}/ (demo-БД: {args.db})", flush=True)
    print(f"Токен POST: {app.token}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Остановка.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
