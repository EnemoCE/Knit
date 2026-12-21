# SPDX-License-Identifier: AGPL-3.0-only
"""Validate the examiner's evidence and keep gold answers out of reader prompts."""
import json
import random

LETTERS = "ABCD"
ABSENT = "В тексте нет ответа"


def validate(question, sources):
    key, kind = question["answer"], question["kind"]
    if kind not in {"link", "absent", "detail", "time", "update"}:
        raise ValueError("kind")
    if set(question["options"]) != set(LETTERS) or not question["question"].strip():
        raise ValueError("options")
    values = {s.strip().casefold() for s in question["options"].values()}
    if len(values) != 4 or "" in values or ABSENT.casefold() in values:
        raise ValueError("duplicate or empty option")
    evidence = question["sources"]
    if kind == "absent":
        if evidence != [] or key != "E":
            raise ValueError("absent")
    elif not evidence or key not in set(LETTERS):
        raise ValueError("evidence")
    for item in evidence:
        quote = item["quote"]
        if not 5 <= len(quote.split()) <= 40 or quote not in sources.get(item["ref"], ""):
            raise ValueError("quote")
    if kind == "link" and len({(i["ref"], i["quote"]) for i in evidence}) < 2:
        raise ValueError("link")
    return dict(question, options={**question["options"], "E": ABSENT})


def prepare(questions, repeat):
    """Same permutation for all methods within a repeat, with E fixed by reader.md."""
    rng = random.Random(19021 + repeat)
    items = list(questions)
    rng.shuffle(items)
    shown, decode = [], {}
    for q in items:
        keys = list(LETTERS)
        rng.shuffle(keys)
        mapping = dict(zip(LETTERS, keys), E="E")
        decode[q["id"]] = mapping
        shown.append(dict(id=q["id"], question=q["question"],
                          options={k: q["options"][v] for k, v in mapping.items()}))
    return json.dumps(shown, ensure_ascii=False), decode


def decode_answers(result, decode):
    answers = result["answers"]
    if set(answers) != set(decode):
        raise ValueError("answer IDs")
    return {k: decode[k][v] for k, v in answers.items()}
