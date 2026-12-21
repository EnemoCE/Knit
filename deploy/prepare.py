# SPDX-License-Identifier: AGPL-3.0-only
"""Prepare a fresh Knit site in this checkout. Never changes the host or firewall."""
from getpass import getpass
from ipaddress import IPv4Address
import os
from pathlib import Path
import re
import secrets
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from knit.report.accounts import email_address


def hostname(value):
    try:
        addr = IPv4Address(value)
    except ValueError:
        label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
        if not re.fullmatch(rf"(?:{label}\.)+[a-z]{{2,63}}", value):
            raise ValueError("Укажите IPv4 или доменное имя без схемы и порта.")
        return value
    if not addr.is_global or addr.is_multicast:
        raise ValueError("Нужен публичный IPv4 сервера.")
    return str(addr).replace(".", "-") + ".sslip.io"


def configuration(root, user, host, email, key):
    if not re.fullmatch(r"/[A-Za-z0-9._/-]+", str(root)) or not re.fullmatch(r"[a-z_][a-z0-9_-]*",user):
        raise ValueError("Используйте обычное имя пользователя Linux и путь без пробелов.")
    if user == "root":
        raise ValueError("Запускайте Knit под обычным пользователем с доступом к sudo.")
    if not email_address(email) or not re.fullmatch(r"[a-zA-Z0-9._-]+",key):
        raise ValueError("Проверьте почту и ключ AITunnel.")
    host = hostname(host)
    settings = f"""KNIT_AUTH=1
KNIT_PUBLIC_ORIGIN=https://{host}
KNIT_ADMIN_EMAIL={email_address(email)}
KNIT_REGISTRATION=invite
KNIT_USER_BUDGET_RUB=300
KNIT_DB=runs/demo.sqlite
CHAINLIT_AUTH_SECRET={secrets.token_urlsafe(48)}
KNIT_API_KEY={key}
KNIT_ALLOW_REMOTE=1
KNIT_BASE=https://api.aitunnel.ru/v1
KNIT_MODEL=mimo-v2.6-pro
"""
    service = f"""[Unit]
Description=Knit
After=network-online.target

[Service]
User={user}
WorkingDirectory={root}
EnvironmentFile={root}/.env
Environment=CHAINLIT_APP_ROOT=runs
ExecStart={root}/.venv/bin/chainlit run knit/report/app.py --host 127.0.0.1 --port 8000 --headless
Restart=on-failure
UMask=0077
PrivateTmp=true

[Install]
WantedBy=multi-user.target
"""
    caddy = f"""{host} {{
    reverse_proxy 127.0.0.1:8000
}}
"""
    return {".env":settings, "runs/knit.service":service, "runs/Caddyfile":caddy}


def main():
    if len(sys.argv) != 3 or not sys.stdin.isatty():
        raise SystemExit("В терминале сервера укажите python deploy/prepare.py IP ПОЧТА")
    os.umask(0o077)
    if any((ROOT / path).exists() for path in (".env", "runs")):
        raise SystemExit("Для первого запуска нужна новая папка проекта без .env и runs.")
    import pwd
    user = pwd.getpwuid(os.getuid()).pw_name
    try:
        files = configuration(ROOT,user,sys.argv[1].lower(),sys.argv[2],getpass("Ключ AITunnel: "))
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    (ROOT / "runs").mkdir()
    for path, text in files.items():
        with (ROOT / path).open("x", encoding="utf-8") as out:
            out.write(text)
    print("Файлы готовы. Задайте пароль командой .venv/bin/python -m knit.report.accounts")
    print("Адрес после запуска и проверки HTTPS — https://" + hostname(sys.argv[1].lower()))


if __name__ == "__main__":
    main()
