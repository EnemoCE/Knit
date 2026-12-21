# SPDX-License-Identifier: AGPL-3.0-only
"""One-time console bootstrap for a demo without SMTP."""
import argparse
import sqlite3
import sys
from pathlib import Path
from getpass import getpass

from ..llm import load_env
from . import Accounts, registration_open

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--reset",action="store_true")
    mode.add_argument("--seed",metavar="EMAIL",help="Скопировать готовую тетрадь в пустой аккаунт")
    parser.add_argument("--from",type=Path,dest="source",metavar="DATABASE")
    args = parser.parse_args()
    if (args.seed is None) != (args.source is None):
        parser.error("--seed и --from нужны вместе")
    load_env()
    accounts = Accounts()
    if args.seed is not None:
        from .seed import seed
        try:
            totals = seed(accounts,args.seed,args.source)
        except ValueError as exc:
            raise SystemExit(str(exc)) from None
        except (OSError, sqlite3.Error):
            raise SystemExit("Проверьте файлы, доступ к ним и структуру подготовленной тетради") from None
        print(f"Чатов — {totals['chats']}, отчётов — {totals['reports']}, версий — {totals['versions']}. "
              "Расход аккаунта — 0 ₽.")
        return
    if not accounts.demo and (registration_open() or args.reset):
        raise SystemExit("Используйте регистрацию и подтверждение по почте.")
    if args.reset:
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


if __name__ == "__main__":
    main()
