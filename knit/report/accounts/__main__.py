# SPDX-License-Identifier: AGPL-3.0-only
"""One-time console bootstrap for a demo without SMTP."""
import sys
from getpass import getpass

from ..llm import load_env
from . import Accounts, registration_open

if __name__ == "__main__":
    load_env()
    accounts = Accounts()
    if not accounts.demo and (registration_open() or sys.argv[1:] == ["--reset"]):
        raise SystemExit("Используйте регистрацию и подтверждение по почте.")
    if sys.argv[1:] == ["--reset"]:
        if not sys.stdout.isatty():
            raise SystemExit("Для восстановления требуется локальный терминал.")
        email = input("Почта владельца аккаунта: ")
        token = accounts.request(email, "recover")
        if token:
            print("Одноразовый путь для владельца аккаунта: /reset#" + token)
        else:
            print("Не удалось создать ссылку.")
        raise SystemExit()
    password = getpass("Пароль первого администратора (12–256 символов): ")
    if password != getpass("Повторите пароль: ") or not accounts.bootstrap(password):
        raise SystemExit("Проверьте пароль и убедитесь, что первый аккаунт ещё не активирован.")
    print("Откройте /login и войдите с почтой первого администратора.")
