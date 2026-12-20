# SPDX-License-Identifier: AGPL-3.0-only
"""Task 07 dev progon: six synthetic play + score chains.

Dev data, not holdout: every chain below is synthetic and lives in the
repository, so it may be shown to the agent and reused as a test. The
holdout gold stays under eval/ and must never appear here.

Chains, in task order:
  add_and_ask      Добавление и запрос       add a source, then query it
  fail_and_recover Сбой и восстановление     a tool failure does not block playback
  budget_stop       Бюджет                    exhaustion drops the remaining steps
  version_change    Смена версии               the current version replaces the old one
  retry             Повтор                      repeats are deduplicated by Memory
  no_answer         Отсутствие ответа           an unrelated question is refused

Gold references carry only the statuses that ``knit.scenarios.play`` emits
(added, answer, tool_error, budget_exhausted); citation fields are added
where playback guarantees a grounded quote in both modes.
"""
import time

from .metrics import score
from .scenarios import play

MODES = ("baseline", "system")


def cases():
    """Return the six synthetic dev chains; gold is dev-only, never holdout."""
    return [
        dict(
            name="add_and_ask",
            steps=[
                dict(op="add", name="заметка", body="кот видит мышь"),
                dict(op="ask", question="кот видит"),
            ],
            gold=[
                dict(status="added", added_version=1),
                dict(status="answer", answer_status="found", source="заметка", version=1, line=1,
                     quote="кот видит мышь"),
            ],
        ),
        dict(
            name="fail_and_recover",
            steps=[
                dict(op="add", name="журнал", body="утром прошёл дождь"),
                dict(op="fail"),
                dict(op="ask", question="прошёл дождь"),
            ],
            gold=[
                dict(status="added", added_version=1),
                dict(status="tool_error"),
                dict(status="answer", answer_status="found", source="журнал", version=1, line=1,
                     quote="утром прошёл дождь"),
            ],
        ),
        dict(
            name="budget_stop",
            steps=[
                dict(op="add", name="архив", body="старый чердак"),
                dict(op="ask", question="чердак"),
                dict(op="budget"),
                dict(op="add", name="поздний", body="не попадёт в отчёт"),
            ],
            gold=[
                dict(status="added", added_version=1),
                dict(status="answer", answer_status="found", source="архив", version=1, line=1,
                     quote="старый чердак"),
                dict(status="budget_exhausted"),
            ],
        ),
        dict(
            name="version_change",
            steps=[
                dict(op="add", name="черновик", body="первая редакция строки"),
                dict(op="add", name="черновик", body="вторая редакция строки"),
                dict(op="ask", question="вторая редакция"),
            ],
            gold=[
                dict(status="added", added_version=1),
                dict(status="added", added_version=2),
                dict(status="answer", answer_status="found", source="черновик", version=2, line=1,
                     quote="вторая редакция строки"),
            ],
        ),
        dict(
            name="retry",
            steps=[
                dict(op="add", name="повтор", body="один и тот же текст"),
                dict(op="ask", question="один текст"),
                dict(op="ask", question="один текст"),
                dict(op="add", name="повтор", body="один и тот же текст"),
            ],
            gold=[
                dict(status="added", added_version=1),
                dict(status="answer", answer_status="found", source="повтор", version=1, line=1,
                     quote="один и тот же текст"),
                dict(status="answer", answer_status="found", source="повтор", version=1, line=1,
                     quote="один и тот же текст"),
                dict(status="added", added_version=1),
            ],
        ),
        dict(
            name="no_answer",
            steps=[
                dict(op="add", name="справка", body="кот спит"),
                dict(op="ask", question="собака бежит"),
            ],
            gold=[
                dict(status="added", added_version=1),
                dict(status="answer", answer_status="insufficient_evidence",
                     citations=[], answer="Недостаточно данных."),
            ],
        ),
    ]


def run_case(case, mode="baseline"):
    """Play one chain and score it against its dev gold reference.

    Returns dict(name, mode, results, checks, elapsed_ms), where ``checks``
    is the ``knit.metrics.score`` report and ``elapsed_ms`` covers playback
    and scoring only.
    """
    start = time.perf_counter()
    results = play(case["steps"], mode=mode)
    report = score(results, case["gold"])
    return dict(name=case["name"], mode=mode, results=results,
                checks=report,
                elapsed_ms=round((time.perf_counter() - start) * 1000, 3))


def run_scenarios():
    """Run every dev chain in both modes; dev data only, never holdout.

    Returns 12 reports (six chains x two modes). ``knit.bench.run(mode)``
    keeps only the entries of its own mode, so each bench report carries
    exactly the six chains of this run's mode.
    """
    return [run_case(case, mode) for case in cases() for mode in MODES]
