# Knit — локальное сравнение

Набор `dev.jsonl, check.jsonl`, SHA-256 `7bad53d72536c1f86aa31ea499a08db6a53e4b24aaf2dba38b5b1ae3cdfb9252`. 13 историй, 3 прогона, раздел `full`.

| Метод | Запросы прошли | P50, мс | P95, мс | P95 контекста, байты | API, USD |
|---|---:|---:|---:|---:|---:|
| baseline | 22/33 | 1.888 | 2.797 | 1332 | 0.00 |
| knit | 30/33 | 2.666 | 3.677 | 922 | 0.00 |

## Проверки и разброс

- baseline. check 5/14, dev 17/19. Прошло по повторам 22, 22, 22. Exact-цитаты 72/72. Операции записи 81/81 с учётом ожидаемых отказов. P95 числа шагов 2. Ошибки инструментов с учётом тестовых таймаутов 3/174.
- knit. check 11/14, dev 19/19. Прошло по повторам 30, 30, 30. Exact-цитаты 102/102. Операции записи 81/81 с учётом ожидаемых отказов. P95 числа шагов 4. Ошибки инструментов с учётом тестовых таймаутов 3/249.

Ответ отображается целиком, поэтому TTFT совпадает с e2e. Контекст измерен в байтах сохранённых фрагментов вместе с метаданными. Время запуска Python и подготовки корпуса измеряется отдельно от запроса. В этом сравнении модель не вызывается, расходы на API равны нулю. Результат относится к синтетическому пилоту и проверяет память.

## Наблюдаемые провалы

- **baseline / REV / шаг 7**. Проверки status, values, evidence. Трейс `c98185e774c44e3eb5a4fa855b97df47`.
  Ожидалось `{"status": "conflict", "values": ["21 день", "28 дней"], "evidence": ["R-02", "R-03"]}`.
  Получено `{"status": "ok", "version": 3, "values": ["28 дней"], "evidence": ["R-03"], "history": [], "context_bytes": 965, "memory_hit": true, "context_frames": 3, "irrelevant_frames": 0, "context_truncated": false, "topic": "срок выдачи", "scope": "global"}`.
- **baseline / NOTE / шаг 3**. Проверки status, values, evidence. Трейс `35012291853e44c3a7c4b76d7f912b89`.
  Ожидалось `{"status": "ok", "values": ["25"], "evidence": ["N-01"]}`.
  Получено `{"status": "unknown", "version": 2, "values": [], "evidence": [], "history": [], "context_bytes": 590, "memory_hit": false, "context_frames": 2, "irrelevant_frames": 0, "context_truncated": false, "topic": "лимит читателей", "scope": "global"}`.
- **baseline / GROW / шаг 5**. Проверки status, values, evidence. Трейс `f4b70a195f214bee93e53ca3739a134a`.
  Ожидалось `{"status": "ok", "values": ["вход через двор"], "evidence": ["D-01"]}`.
  Получено `{"status": "unknown", "version": 4, "values": [], "evidence": [], "history": [], "context_bytes": 1332, "memory_hit": false, "context_frames": 4, "irrelevant_frames": 4, "context_truncated": true, "topic": "схема прохода", "scope": "global"}`.
- **baseline / RETRACT / шаг 3**. Проверки status, evidence. Трейс `57b69764994e4a2bb6e6a4145a61ec49`.
  Ожидалось `{"status": "withdrawn", "values": [], "evidence": ["P-02"], "history": ["P-01", "P-02"]}`.
  Получено `{"status": "unknown", "version": 2, "values": [], "evidence": [], "history": ["P-01", "P-02"], "context_bytes": 650, "memory_hit": false, "context_frames": 2, "irrelevant_frames": 0, "context_truncated": false, "topic": "часы экскурсии", "scope": "global"}`.
- **baseline / RETRACT / шаг 5**. Проверки status, evidence. Трейс `76c02b17c265499f9c974b00ae2e20a7`.
  Ожидалось `{"status": "withdrawn", "values": [], "evidence": ["P-02"]}`.
  Получено `{"status": "unknown", "version": 2, "values": [], "evidence": [], "history": [], "context_bytes": 650, "memory_hit": false, "context_frames": 2, "irrelevant_frames": 0, "context_truncated": false, "topic": "часы экскурсии", "scope": "global"}`.
- **baseline / CONFLICT / шаг 3**. Проверки evidence. Трейс `8986e1bb68a1415f8c112f1b97524f81`.
  Ожидалось `{"status": "ok", "values": ["30 дней"], "evidence": ["E-01", "E-02"]}`.
  Получено `{"status": "ok", "version": 2, "values": ["30 дней"], "evidence": ["E-02"], "history": [], "context_bytes": 616, "memory_hit": true, "context_frames": 2, "irrelevant_frames": 0, "context_truncated": false, "topic": "срок хранения", "scope": "global"}`.
- **baseline / CONFLICT / шаг 5**. Проверки status, values, evidence. Трейс `17c9a839b3bb4d21823981b5c79cf038`.
  Ожидалось `{"status": "conflict", "values": ["30 дней", "60 дней"], "evidence": ["E-01", "E-02", "E-03"]}`.
  Получено `{"status": "ok", "version": 3, "values": ["60 дней"], "evidence": ["E-03"], "history": [], "context_bytes": 922, "memory_hit": true, "context_frames": 3, "irrelevant_frames": 0, "context_truncated": false, "topic": "срок хранения", "scope": "global"}`.
- **baseline / CONFLICT / шаг 6**. Проверки evidence. Трейс `2be0f3f34e2244929016d8bc73075fa4`.
  Ожидалось `{"status": "ok", "values": ["30 дней"], "evidence": ["E-01", "E-02"]}`.
  Получено `{"status": "ok", "version": 2, "values": ["30 дней"], "evidence": ["E-02"], "history": [], "context_bytes": 616, "memory_hit": true, "context_frames": 2, "irrelevant_frames": 0, "context_truncated": false, "topic": "срок хранения", "scope": "global"}`.
- **baseline / PARAPHRASE / шаг 2**. Проверки status, values, evidence. Трейс `affc4d5a230441ce9415fa99792efc25`.
  Ожидалось `{"status": "ok", "values": ["14 дней"], "evidence": ["a"]}`.
  Получено `{"status": "unknown", "version": 1, "values": [], "evidence": [], "history": [], "context_bytes": 0, "memory_hit": false, "context_frames": 0, "irrelevant_frames": 0, "context_truncated": false}`.
- **baseline / COMPOUND / шаг 2**. Проверки status, values, evidence. Трейс `05e44fb857474dfb9f3b594f557fd4cd`.
  Ожидалось `{"status": "ok", "values": ["21 день", "суббота"], "evidence": ["b", "c"]}`.
  Получено `{"status": "clarify", "version": 1, "values": [], "evidence": [], "history": [], "context_bytes": 0, "memory_hit": false, "context_frames": 0, "irrelevant_frames": 0, "context_truncated": false, "choices": [["день встречи", "global"], ["срок выдачи", "global"]]}`.
- **baseline / CONTEXT / шаг 2**. Проверки status, values, evidence. Трейс `0c1c8ffb569d41f39f92c14ce00bf4ec`.
  Ожидалось `{"status": "conflict", "values": ["36", "48"], "evidence": ["d", "e"]}`.
  Получено `{"status": "ok", "version": 1, "values": ["48"], "evidence": ["e"], "history": [], "context_bytes": 263, "memory_hit": true, "context_frames": 1, "irrelevant_frames": 0, "context_truncated": true, "topic": "число мест", "scope": "global"}`.
- **knit / PARAPHRASE / шаг 2**. Проверки status, values, evidence. Трейс `08e258706a4545f7adfffa623b451870`.
  Ожидалось `{"status": "ok", "values": ["14 дней"], "evidence": ["a"]}`.
  Получено `{"status": "unknown", "version": 1, "values": [], "evidence": [], "history": [], "context_bytes": 0, "memory_hit": false, "context_frames": 0, "irrelevant_frames": 0, "context_truncated": false}`.
- **knit / COMPOUND / шаг 2**. Проверки status, values, evidence. Трейс `df525c93e28c473f83ab193e643cc35d`.
  Ожидалось `{"status": "ok", "values": ["21 день", "суббота"], "evidence": ["b", "c"]}`.
  Получено `{"status": "clarify", "version": 1, "values": [], "evidence": [], "history": [], "context_bytes": 0, "memory_hit": false, "context_frames": 0, "irrelevant_frames": 0, "context_truncated": false, "choices": [["день встречи", "global"], ["срок выдачи", "global"]]}`.
- **knit / CONTEXT / шаг 2**. Проверки status, values, evidence. Трейс `d90f327d64ca40c88ef57ae65666544d`.
  Ожидалось `{"status": "conflict", "values": ["36", "48"], "evidence": ["d", "e"]}`.
  Получено `{"status": "partial", "version": 1, "values": [], "evidence": [], "history": [], "context_bytes": 263, "memory_hit": false, "context_frames": 1, "irrelevant_frames": 0, "context_truncated": true, "topic": "число мест", "scope": "global", "reason": "Фрагменты не помещаются в контекст"}`.
