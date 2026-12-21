# SPDX-License-Identifier: AGPL-3.0-only
"""Open answers, two independent blind controls and a separate, context-free judge."""
import json
from decimal import Decimal

from knit.report.chat import model_client
from .contexts import size
from .limits import JUDGE, JUDGE_INPUT, JUDGE_OUTPUT, spent, unknown_reserve, StopRun
from .readers import Pilot, prompt

JUDGE_LIMIT = 16384
RANK = ("incorrect", "partial", "correct")
ERRORS = {"stale", "one_side", "abstained", "invented", "incomplete", "other"}


def answers(data, ids):
    values = data["answers"]
    if not isinstance(values, dict) or set(values) != ids or any(
            not isinstance(v, str) or not v.strip() for v in values.values()):
        raise ValueError("Invalid answer IDs or text")
    return values


def grades(data, ids):
    values = data["grades"]
    if not isinstance(values, dict) or set(values) != ids:
        raise ValueError("Invalid grade IDs")
    for item in values.values():
        verdict = item["verdict"]
        allowed = {"none"} if verdict == "correct" else ERRORS
        if verdict not in RANK or item["error"] not in allowed or not isinstance(item["missing"], str):
            raise ValueError("Invalid verdict or error")
    return values


def combine(a, b):
    votes = [a, b]
    worst = min(votes, key=lambda x: RANK.index(x["verdict"]))
    return dict(worst, agree=a["verdict"] == b["verdict"], votes=votes)


def select(questions, controls):
    if len(controls) != 2 or controls[0]["trace"] == controls[1]["trace"]:
        raise ValueError("Two independent blind readings required")
    return [q for q in questions if q["kind"] == "absent" or not any(
        vote["verdict"] == "correct" for control in controls
        for vote in control["grades"][q["id"]]["votes"])]


class OpenPilot(Pilot):
    def __init__(self, store, client, tok, limit, *, judge=None):
        super().__init__(store, client, tok, limit)
        other = judge if judge is not None else model_client(JUDGE)
        if other.model_name != JUDGE or client.model_name != "mimo-v2.6-pro":
            raise ValueError("This pilot requires MiMo and DeepSeek V4 Pro 0813")
        self.judge = Pilot(store, other, tok, limit)
        other.extra_body.pop("provider", None)
        other.extra_body.update(max_tokens=JUDGE_LIMIT, thinking={"type": "enabled"}, reasoning_effort="high", response_format={"type": "json_object"})
        self.judge.budget = self._judge_budget

    def _judge_budget(self, messages, params):
        # UTF-8 bytes overestimate the input. The output is hard-limited.
        raw = json.dumps(messages, ensure_ascii=False).encode()
        reserve = (len(raw)+4096)*JUDGE_INPUT+JUDGE_LIMIT*JUDGE_OUTPUT+Decimal("0.10")
        db = self.store.db
        if spent(db)+unknown_reserve(db)+reserve > self.budget.maximum:
            raise StopRun("Недостаточно бюджета для следующего вызова судьи")

    async def read(self, method, context, questions, repeat):
        ids = {q["id"] for q in questions}
        if not ids or len(ids) != len(questions):
            raise ValueError("Empty or duplicate question IDs")
        # Give fresh batches compact IDs matching the prompt examples. Preserve
        # the original wire IDs for a previously recorded (possibly partial) run.
        key = f"{method}/{repeat}"
        old = self.store.db.execute(
            "SELECT request FROM model_calls WHERE user_ref=? AND caller='reader' AND outcome='ok' LIMIT 1",
            (key,)).fetchone()
        wire = {q["id"]: f"q{i}" for i,q in enumerate(questions, 1)}
        if old:
            previous = json.loads(json.loads(old[0])[-1]["content"].rsplit("\n\n", 1)[-1])
            if [r["id"] for r in previous] == [q["id"] for q in questions]:
                wire = {qid:qid for qid in ids}
        expected = set(wire.values())
        shown = [{"id": wire[q["id"]], "question": q["question"]} for q in questions]
        instruction = prompt("reader" if context else "reader-blind")
        messages = [dict(role="user", content=context)] if context else []
        messages.append(dict(role="user", content=instruction+"\n\n"+json.dumps(shown, ensure_ascii=False)))
        replies, trace = await self.call("reader", key, messages, instruction, lambda d: answers(d, expected))
        replies = {orig:replies[i] for orig,i in wire.items()}
        exam = [dict(id=wire[q["id"]], question=q["question"], answer=q["answer"],
                     key_points=q["key_points"], wrong_if=q["wrong_if"],
                     reader_answer=replies[q["id"]]) for q in questions]
        rubric = prompt("judge")
        votes, traces = [], []
        for i in (1, 2):
            data = exam if i == 1 else exam[::-1]
            messages = [dict(role="system", content=rubric),
                        dict(role="user", content=json.dumps(data, ensure_ascii=False))]
            vote, ref = await self.judge.call("judge", f"{key}/judge/{i}", messages,
                                              rubric, lambda d: grades(d, expected))
            votes.append({orig:vote[i] for orig,i in wire.items()})
            traces.append(ref)
        return dict(method=method, repeat=repeat, trace=trace, answers=replies,
                    context_tokens=size(self.tok, context), judge_traces=traces,
                    grades={q["id"]: combine(*(v[q["id"]] for v in votes)) for q in questions})
