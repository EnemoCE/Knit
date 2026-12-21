# SPDX-License-Identifier: AGPL-3.0-only
"""Write a public report containing aggregate character counts, never notebook text."""
import argparse
from contextlib import closing
from pathlib import Path
import sqlite3

from knit.report.report_size import saved


def versions(path):
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        rows = db.execute("SELECT book, number FROM report_versions ORDER BY number").fetchall()
        if len({book for book, n in rows}) != 1:
            raise ValueError("Ожидается один отчёт")
        return [(n, saved(db, book, n)) for book, n in rows]


def table(groups):
    lines = ["| Разговор | Версия | Знаков в разговоре | В отчёте | Из них в подробностях | Доля отчёта |",
             "|---|---:|---:|---:|---:|---:|"]
    for title, rows in groups:
        for n, size in rows:
            counts = " | ".join(f"{v:,}".replace(",", " ") for v in (size.chat, size.report, size.details))
            lines.append(f"| {title} | {n} | {counts} | {size.share} |")
    return lines


def render(before, after, archive=None):
    labels = ("Калибровочный", "Чат Никиты")
    groups = [(title, versions(path)) for title,path in zip(labels,before)]
    lines = ["# Размер отчётов", "", "За 100 % принят текст реплик пользователя и ассистента, учтённых "
             "к моменту публикации версии. Повторно обработанные реплики считаются один раз. "
             "Статьи, вложения и выдача инструментов исключены.", "",
             "В отчёте считаются знаки заголовков и текста разделов, включая свёрнутые подробности. "
             "Разметка, атрибуты ссылок, цитаты в атрибутах, литература и список реплик в конце исключены. "
             "Доля считается по знакам, а стоимость модели зависит от числа токенов.", "",
             "## До обновления", "", *table(groups), "", "## После обновления", ""]
    if after:
        updates = []
        for (title, old),path in zip(groups, after):
            new = versions(path)
            if new[:-1] != old or new[-1][1].chat != old[-1][1].chat:
                raise ValueError("Сравниваемые версии не соответствуют одному повтору")
            updates.append((title, new[-1:]))
        lines += ["На копиях обоих отчётов повторено последнее обновление. Ориентир редактора — около половины "
                  "длины разговора. Размер не влияет на публикацию.", "", *table(updates), ""]
    else:
        lines += ["Повтор последнего обновления пока не завершён.", ""]
    if archive:
        lines += ["## Первая серия калибровки", "",
                  "В этой серии редактор обновлял отчёт после каждого ответа первой сессии. "
                  "Номера версий независимы от двух таблиц выше.", "",
                  *table([("Калибровочный", versions(archive))]), ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    pair = ("CALIBRATION", "PERSONAL")
    parser.add_argument("--before", type=Path, nargs=2, metavar=pair, required=True)
    parser.add_argument("--after", type=Path, nargs=2, metavar=pair)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--output", type=Path, default=Path("results/report/SIZE.md"))
    args = parser.parse_args()
    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_text(render(args.before, args.after, args.archive), encoding="utf-8")


if __name__ == "__main__":
    main()
