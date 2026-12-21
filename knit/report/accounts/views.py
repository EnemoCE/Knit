# SPDX-License-Identifier: AGPL-3.0-only
"""Same-origin account pages and a gate outside Chainlit's HTTP and Socket.IO routes."""
import asyncio
import logging
import os
import secrets
import smtplib
import ssl
from contextlib import closing
from email.message import EmailMessage
from html import escape

from chainlit.auth import clear_auth_cookie, create_jwt, decode_jwt, get_token_from_cookies, set_auth_cookie
from chainlit.user import User
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from jwt import InvalidTokenError
from markdown_it import MarkdownIt
from starlette.requests import HTTPConnection

from . import origin as site
from . import budget, Accounts, _session, email_address, owner, password_ok
from .. import dashboard
from ..store import Store

PUBLIC = {"/teacher", "/login", "/register", "/recover", "/verify", "/reset"}
NOTICE = "Если адрес подходит, мы отправим письмо со ссылкой. Ссылка действует один час."
LABELS = {"register": "Подтвердить почту", "recover": "Сменить пароль", "invite": "Создать пароль"}


class Gate:
    def __init__(self, app, accounts):
        self.app, self.accounts = app, accounts

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        connection = HTTPConnection(scope)
        ws = scope["type"] == "websocket"
        expected = site.expected(connection)
        origin = connection.headers.get("origin")
        if (not expected or
                (origin and origin != expected) or
                ((ws or scope.get("method") not in ("GET", "HEAD")) and origin != expected)):
            if ws:
                return await send({"type": "websocket.close", "code": 1008})
            return await Response(status_code=403)(scope, receive, send)
        if expected == site.public():
            scope = dict(scope, scheme="wss" if ws else "https")
            # Chainlit sets Secure only for SameSite=None. Keep Lax and secure all
            # login, renewal and deletion cookies on this public origin.
            downstream = send

            async def secure_send(message):
                if message["type"] == "http.response.start":
                    headers = [(key, value + b"; Secure" if key.lower() == b"set-cookie"
                                and b"secure" not in value.lower().split(b"; ") else value)
                               for key, value in message.get("headers", [])]
                    message = dict(message, headers=headers)
                await downstream(message)
            send = secure_send
        path = scope["path"]
        if path == "/register" and not site.registration_open() and not ws:
            return await Response(status_code=404)(scope, receive, send)
        if not ws and path in ("/auth/header","/auth/jwt"):
            return await Response(status_code=404)(scope, receive, send)
        if not ws and path in PUBLIC:
            return await self.app(scope, receive, send)
        token = get_token_from_cookies(connection.cookies)
        try:
            account = self.accounts.lookup(decode_jwt(token).identifier) if token else None
        except (InvalidTokenError, ValueError, KeyError, TypeError):
            account = None
        if not account:
            if ws:
                return await send({"type": "websocket.close", "code": 1008})
            redirect = path == "/" or "text/html" in connection.headers.get("accept", "")
            response = RedirectResponse("/login", 303) if redirect else Response(status_code=401)
            return await response(scope, receive, send)
        marker = _session.set((self.accounts, account.subject))
        try:
            await self.app(scope, receive, send)
        finally:
            _session.reset(marker)


def send_mail(address, action, link):
    try:
        msg = EmailMessage()
        msg["Subject"] = "Knit · " + LABELS[action]
        msg["From"] = os.environ["KNIT_SMTP_FROM"]
        msg["To"] = address
        msg.set_content(f"{LABELS[action]} в Knit\n\n{link}\n\nСсылка действует один час. "
                        "Если вы не запрашивали письмо, проигнорируйте его.")
        host = os.environ["KNIT_SMTP_HOST"]
        port = int(os.getenv("KNIT_SMTP_PORT", "587"))
        context = ssl.create_default_context()
        smtp = (smtplib.SMTP_SSL(host, port, timeout=15, context=context) if port == 465
                else smtplib.SMTP(host, port, timeout=15))
        with smtp:
            if port != 465:
                smtp.starttls(context=context)
            if os.getenv("KNIT_SMTP_USER"):
                smtp.login(os.environ["KNIT_SMTP_USER"], os.environ["KNIT_SMTP_PASSWORD"])
            smtp.send_message(msg)
    except Exception:
        logging.getLogger(__name__).error("Knit · не удалось отправить письмо, проверьте настройки SMTP")


def page(title, html, *, wide=False, fragment=False):
    nonce = secrets.token_urlsafe(24)
    script = ""
    if fragment:
        # Fragments stay off the wire, including in proxy and server access logs.
        script = f"""<script nonce="{nonce}">
        const field=document.querySelector('[name=token]');
        field.value=location.hash.slice(1);
        history.replaceState(null,'',location.pathname);
        </script>"""
    if 'name="password"' in html:
        script += f'<script nonce="{nonce}">' + """
        const password = document.querySelector('[name=password]');
        const repeat = document.querySelector('[name=confirm_password]');
        const toggle = document.querySelector('#show-password');
        toggle.addEventListener('click', () => {
            const show = password.type === 'password';
            for (const field of [password, repeat]) {
                if (field) field.type = show ? 'text' : 'password';
            }
            toggle.textContent = show ? 'Скрыть пароль' : 'Показать пароль';
            toggle.setAttribute('aria-pressed', String(show));
        });
        if (repeat) {
            const check = () => repeat.setCustomValidity(
                repeat.value && repeat.value !== password.value ? 'Пароли не совпадают' : ''
            );
            password.addEventListener('input', check);
            repeat.addEventListener('input', check);
            password.form.addEventListener('submit', event => {
                check();
                if (!repeat.reportValidity()) event.preventDefault();
            });
        }
        </script>"""
    return HTMLResponse(f"""<!doctype html><html lang="ru"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1"><title>{title} · Knit</title>
    <style>body{{margin:0;background:#f7f8fb;color:#242638;font:16px/1.5 system-ui}}
    main{{max-width:{'1100px' if wide else '390px'};margin:6vh auto;padding:clamp(18px,4vw,36px);
    background:white;border:1px solid #e4e6f0;border-radius:20px;overflow:auto}}
    h1{{font-size:26px;margin:12px 0 24px}}h2{{font-size:19px;margin-top:30px}}
    strong{{font-size:21px;color:#554bd8}}a{{color:#5146c9}}nav{{margin-top:24px}}
    nav,a,form{{display:flex;gap:12px;flex-wrap:wrap;align-items:center}}label,input{{width:100%}}
    input,button{{font:inherit;border:1px solid #d5d7e3;border-radius:10px;padding:10px 12px;box-sizing:border-box}}
    button{{background:#554bd8;color:white;border:0;cursor:pointer}}td,th{{text-align:left;
    padding:12px;border-bottom:1px solid #e4e6f0}}td button{{font-size:13px;padding:5px}}
    #show-password{{color:#5146c9;background:transparent;padding:5px 0;margin-left:auto;font-size:14px}}
    #show-password:hover{{text-decoration:underline}}
    .teacher{{display:block;margin-top:22px;border:1px solid #554bd8;border-radius:10px;
    color:#463abf;font-weight:600;text-align:center;padding:11px;text-decoration:none}}
    .teacher:hover,.teacher:focus-visible{{background:#eeedff}}
    small{{color:#5d6177}}table{{border-collapse:collapse}}</style>
    <main><strong>Knit</strong><h1>{title}</h1>{html}</main>{script}</html>""",
    headers={"Cache-Control": "no-store", "Referrer-Policy": "same-origin",
             "Content-Security-Policy": f"default-src 'none'; script-src 'nonce-{nonce}'; "
             "style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"})


EMAIL = '<label>Почта<input type="email" name="email" autocomplete="email" required maxlength="254"></label>'


def navigation():
    register = '<a href="/register">Регистрация</a>' if site.registration_open() else ""
    return f'<nav><a href="/login">Войти</a>{register}<a href="/recover">Забыли пароль?</a></nav>'


def password_fields(path):
    creating = path in ("/register", "/teacher", "/reset")
    label = "Новый пароль" if creating else "Пароль"
    if path == "/verify":
        label = "Пароль из формы регистрации"
    purpose = "new-password" if creating else "current-password"
    field = f"""<label>{label}<input type="password" name="password" required
        autocomplete="{purpose}" minlength="12" maxlength="256"></label>"""
    if creating:
        field += """<label>Повторите пароль<input type="password" name="confirm_password"
            autocomplete="new-password" required minlength="12" maxlength="256"></label>"""
    return field + """<small>От 12 до 256 символов</small>
        <button id="show-password" type="button" aria-pressed="false">Показать пароль</button>
        <div style="width:100%;height:0"></div>"""


def form(path, notice=""):
    if path == "/teacher":
        return page("Регистрация преподавателя", f"""
            <p>Сообщите организатору свою почту и получите приглашение. Вставьте ссылку или код из него и придумайте пароль.</p>
            <p role="status">{escape(notice)}</p>
            <form method="post" action="/teacher">
            <label>Ссылка или код приглашения<input name="invitation" autocomplete="off"
            autocapitalize="none" spellcheck="false" maxlength="1024" required></label>
            {password_fields(path)}
            <button>Зарегистрироваться</button></form>
            <nav><a href="/login">Уже есть аккаунт? Войти</a></nav>""")
    title = {"/login": "Войти", "/register": "Создать аккаунт", "/recover": "Восстановить доступ",
             "/verify": "Подтвердить почту", "/reset": "Задать новый пароль"}[path]
    fragment = path in ("/verify", "/reset")
    fields = '<input type="hidden" name="token">' if fragment else EMAIL
    if path != "/recover":
        fields += password_fields(path)
    teacher = ('<a class="teacher" href="/teacher">Регистрация преподавателя</a>'
               if path == "/login" and not site.registration_open() else "")
    return page(title, f'<p>{notice}</p><form method="post" action="{path}">{fields}'
                f'<button>{title}</button></form>{teacher}{navigation()}', fragment=fragment)


def admin_page(accounts, admin):
    body = ('<h2>Пригласить преподавателя</h2>'
            '<form method="post">' + EMAIL + '<button name="action" value="invite">Пригласить</button>'
            '</form><table><tr><th>Почта</th><th>Подтверждена</th><th>Создан</th>'
            '<th>Вход</th><th>Чаты</th><th>Расходы</th><th>Лимит, ₽</th><th>Управление</th></tr>')
    for row in accounts.users():
        label = escape(row["email"]) + (" · админ" if row["admin"] else "")
        if row["blocked"]:
            label += " · заблокирован"
        commands = []
        if not admin.subject.startswith(row["uid"] + "."):
            if row["blocked"]:
                commands = [("unblock", "Разблокировать")]
            else:
                commands = [("block", "Заблокировать")]
                if row["confirmed"]:
                    if not accounts.demo:
                        commands.append(("recover", "Сброс пароля"))
                    if not row["admin"]:
                        commands.append(("promote", "Сделать админом"))
                else:
                    commands.append(("invite", "Пригласить снова"))
        buttons = "".join(f'<button name="action" value="{key}">{text}</button>' for key, text in commands)
        amount = budget.rubles(row["budget_kopecks"])
        value = "" if row["budget_kopecks"] is None else str(amount)
        hint = "Общий" if amount is None else str(amount)
        body += f"""<tr><td>{label}</td><td>{'да' if row['confirmed'] else 'нет'}</td>
        <td>{row['created']}</td><td>{row['last_login'] or '—'}</td><td>{row['chats']}</td>
        <td>{row['cost']:.2f} ₽</td>
        <td><form method="post"><input type="hidden" name="uid" value="{row['uid']}">
        <input aria-label="Лимит для {escape(row['email'])}" name="amount" type="number" step="0.01"
            min="0" style="min-width:100px" placeholder="{hint}" value="{value}">
        <button name="action" value="budget">Сохранить</button></form></td><td><form method="post">
        <input type="hidden" name="uid" value="{row['uid']}">
        <input type="hidden" name="email" value="{escape(row['email'])}">{buttons}</form></td></tr>"""
    body += '</table><small>Пустое поле возвращает лимит по умолчанию. Ноль отключает платные запросы.</small><nav><a href="/">К чатам</a><a href="/dashboard">Моя статистика</a></nav>'
    if accounts.demo:
        body += ("<h2>Приглашения</h2>"
                 "<p>Передайте каждому участнику только его ссылку. Она действует один час. "
                 "Письма автоматически не отправляются.</p>")
        for email, action, link in accounts.links():
            body += f'<a href="{escape(link)}">{escape(email)} · {LABELS[action]}</a>'
            if action == "invite":
                body += f'<input aria-label="Ссылка для {escape(email)}" readonly value="{escape(link)}">'
    return page("Пользователи", body, wide=True)


def install(app):
    site.registration_open()
    accounts = Accounts()
    if not accounts.demo and not os.getenv("KNIT_SMTP_FROM"):
        raise RuntimeError("Укажите KNIT_SMTP_FROM")
    os.environ["CHAINLIT_CUSTOM_AUTH"] = "1"
    app.add_middleware(Gate, accounts=accounts)
    routes = APIRouter()

    hashes = asyncio.Semaphore(2)

    async def deliver(request, tasks, email, action, password=""):
        # Never turn the demo admin panel into a password-reset inbox for other users.
        if accounts.demo and action == "recover":
            return
        async with hashes:
            token = await asyncio.to_thread(accounts.request, email, action, password)
        if token:
            path = "verify" if action == "register" else "reset"
            base = site.public() or str(request.base_url).rstrip("/")
            link = f"{base}/{path}#{token}"
            if accounts.demo:
                accounts.preview(token, link)
            else:
                tasks.add_task(send_mail, email, action, link)

    def inputs(data):
        return email_address(str(data.get("email", ""))), str(data.get("password", ""))

    async def access(request: Request, tasks: BackgroundTasks):
        path = request.url.path
        if request.method == "GET":
            return form(path)
        data = await request.form()
        email, password = inputs(data)
        action = path[1:]
        address = site.client_address(request)
        if not accounts.limit(address, email or address, action):
            return Response("Слишком много попыток. Попробуйте через 15 минут.", status_code=429)
        if path in ("/teacher", "/register", "/reset") and password != data.get("confirm_password"):
            return form(path, "Пароли не совпадают. Если вы перешли по ссылке, откройте её ещё раз.")
        if path == "/teacher":
            invitation = str(data.get("invitation", "")).strip()
            base = site.public() or str(request.base_url).rstrip("/")
            token = invitation.removeprefix(base + "/reset#")
            async with hashes:
                valid = await asyncio.to_thread(accounts.activate, token, password, purpose="invite")
            if valid:
                return form("/login", "Аккаунт создан. Войдите с почтой, на которую вас пригласили.")
            return form(path, "Проверьте пароль и приглашение. Ссылка одноразовая и действует один час.")
        if path in ("/verify", "/reset"):
            async with hashes:
                valid = await asyncio.to_thread(accounts.activate, str(data.get("token", "")), password)
            if valid:
                return form("/login", "Пароль сохранён. Теперь можно войти.")
            return page("Проверьте ссылку и пароль", "Откройте ссылку из письма ещё раз или запросите новую." + navigation())
        if path == "/login":
            async with hashes:
                subject = await asyncio.to_thread(accounts.login, email, password)
            if not subject:
                return form(path, "Не удалось войти. Проверьте почту и пароль.")
            response = RedirectResponse("/", 303)
            set_auth_cookie(request, response, create_jwt(User(identifier=subject, display_name="Knit")))
            return response
        if path == "/register" and not password_ok(password):
            return form(path, "Нужен пароль длиной от 12 до 256 символов.")
        await deliver(request, tasks, email, action, password)
        if accounts.demo:
            notice = ("Для сброса пароля обратитесь к владельцу сервера." if action == "recover" else
                      "Попросите администратора передать ссылку для подтверждения регистрации. "
                      "Ссылка действует один час.")
            return page("Локальная проверка", notice + navigation())
        return page("Проверьте почту", NOTICE + navigation())

    for path in PUBLIC:
        routes.add_api_route(path, access, methods=["GET", "POST"])

    @routes.get("/account")
    def profile():
        actor = owner()
        with accounts.db() as db:
            email = db.execute("SELECT email FROM accounts WHERE uid=?",
                               (actor.subject.partition(".")[0],)).fetchone()[0]
        manage = '<a href="/admin">Пользователи</a>' if actor.admin else ""
        return page("Аккаунт", f'<p>{escape(email)}</p><form method="post" action="/logout">'
                    '<button>Выйти</button></form><nav><a href="/">К чатам</a>'
                    f'<a href="/dashboard">Статистика</a>{manage}</nav>')

    @routes.post("/logout")
    def logout(request: Request):
        accounts.logout(owner().subject)
        response = Response('{"success":true}', media_type="application/json")
        if "text/html" in request.headers.get("accept", ""):
            response = RedirectResponse("/login", 303)
        clear_auth_cookie(request, response)
        return response

    @routes.api_route("/admin", methods=["GET", "POST"])
    async def admin(request: Request, tasks: BackgroundTasks):
        actor = owner()
        if not actor.admin:
            raise HTTPException(403)
        if request.method == "GET":
            return admin_page(accounts, actor)
        data = await request.form()
        action = str(data.get("action", ""))
        if action in ("invite", "recover"):
            if not accounts.limit(actor.subject, inputs(data)[0], "admin-" + action):
                raise HTTPException(429)
            await deliver(request, tasks, inputs(data)[0], action)
        elif action == "budget":
            try:
                if "amount" not in data or not accounts.set_budget(
                        actor.subject, str(data.get("uid", "")), str(data["amount"])):
                    raise HTTPException(400)
            except ValueError as exc:
                raise HTTPException(400, detail=str(exc)) from None
        elif not accounts.change(actor.subject, str(data.get("uid", "")), action):
            raise HTTPException(400)
        return RedirectResponse("/admin", 303)

    @routes.get("/dashboard")
    @routes.get("/dashboard/{book}")
    def stats(book: str | None = None):
        with closing(Store()) as store:
            if book is not None and book != store.book:
                raise HTTPException(404)
            with closing(dashboard.journal(owner().path)) as db:
                data = dashboard.metrics(db, book=store.book)
        text = MarkdownIt("commonmark", {"html": False}).enable("table").render(dashboard.markdown(data))
        return page("Моя статистика", '<a href="/">К чатам</a>' + text, wide=True)

    app.router.routes[0:0] = routes.routes
    return accounts
