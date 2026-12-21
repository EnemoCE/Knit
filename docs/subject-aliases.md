# Названия объектов в одной тетради

Прямой импорт для чата. Каждый обработчик открывает Memory с идентификатором
тетради и закрывает соединение после работы. Отдельный HTTP-процесс не нужен.

```python
from knit.memory import Memory
from knit.research import Book

memory = Memory(":memory:", "demo")
book = Book(memory)
long = "ventral tegmental area"
memory.put("a", "VTA dopamine neurons make up 65% of cells")
memory.put("b", "In the ventral tegmental area, 55% of neurons are dopaminergic")
book.confirm("a", 1, 1, "vta", "share", "65%", "2026-12-21", 0.9)
fid = book.confirm("b", 1, 1, long, "share", "55%", "2026-12-21", 0.9)
book.add_alias(long, "vta", "Проверено по глоссарию")
assert book.inspect("vta", "share")["status"] == "conflict"
assert book.subjects()[0]["aliases"] == [long]
book.remove_alias(long, "Раздельная проверка источников")
assert len(book.groups()) == 2
assert len(book.alias_history()) == 2
memory.close()
```

Пример проверяет механику группировки при заданном общем ключе.
Доля среди всех клеток и доля среди нейронов имеют разные знаменатели.
В исследовании для них нужны разные ключи, пока сопоставимость не установлена.

Если соответствие известно при записи, можно сразу передать
`subject="vta", mention="ventral tegmental area"`. Аналогично работают
`value="nucleus accumbens", value_mention="NAc"`. Эти параметры доступны
и в POST /v1/facts. Проверяются слова в строке, смысл соответствия подтверждает
человек. Явное указание при записи не создаёт глобального правила и не отменяется
через remove_alias. Для обратимого объединения сохраняйте исходные названия.

Правила действуют внутри тетради на полное имя предмета и полное значение.
Один псевдоним указывает прямо на основной термин. Цепочки запрещены.
При изменении связанных правил прежний выбор теряет силу. Источник,
идентификатор факта и цитата сохраняются. В inspect доступны original_subject,
original_value, mention и value_mention. Для сравнения значений сворачиваются
регистр, пробелы, десятичная запятая и пробел перед знаком процента.
Пересчёта единиц измерения нет. История правил доступна через alias_history().

Проверка из корня проекта через
`python -m unittest discover -s tests -p test_subject_aliases.py`.
