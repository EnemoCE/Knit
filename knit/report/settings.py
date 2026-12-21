# SPDX-License-Identifier: AGPL-3.0-only
"""Model, search and report preferences shared across chats. The caller owns storage and transactions."""
import re
from collections.abc import Collection, Mapping, MutableMapping
from dataclasses import dataclass


@dataclass(frozen=True)
class ModelChoice:
    assistant: str
    editor: str
    follow_assistant: bool


def read(storage: Mapping[str, str], default: str) -> ModelChoice:
    assistant = storage.get("assistant") or default
    editor = storage.get("editor")
    return ModelChoice(assistant, editor or assistant, not editor)


def save(storage: MutableMapping[str, str], assistant: str, editor: str | None = None) -> None:
    """An omitted or blank editor follows the assistant. An explicit ID stays pinned."""
    assistant = assistant.strip()
    editor = (editor or "").strip()
    if not assistant:
        raise ValueError("Укажите модель ассистента.")
    storage["assistant"] = assistant
    if editor:
        storage["editor"] = editor
    else:
        storage.pop("editor", None)


def reset(storage: MutableMapping[str, str]) -> None:
    storage.pop("assistant", None)
    storage.pop("editor", None)


def unknown(model: str, models: Collection[str]) -> bool:
    """A missing ID warrants a warning but does not prevent saving a manual choice."""
    return model.strip() not in models


SOURCE_LABELS = {
    "web": "Интернет (платно)",
    "arxiv": "arXiv",
    "openalex": "OpenAlex",
    "europepmc": "Europe PMC",
}


def _domain(value):
    """Validate a bare site name without resolving it. The fetcher checks each network hop."""
    try:
        name = value.strip().removesuffix(".").encode("idna").decode("ascii").lower()
    except (AttributeError, UnicodeError):
        name = ""
    if (len(name) > 253 or name.endswith((".localhost", ".local", ".internal"))
            or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]", name)):
        raise ValueError("Укажите домен открытого сайта без протокола и пути, например nature.com.")
    return name


def sources_read(storage):
    """An absent selection enables all built-ins. An explicit empty selection disables search."""
    if "sources" not in storage:
        return dict.fromkeys(SOURCE_LABELS, True)
    return {**dict.fromkeys(SOURCE_LABELS, False), **storage["sources"]}


def sources_save(storage, sources):
    """Replace the complete selection, preserving disabled custom sites."""
    result = {}
    for key, enabled in sources.items():
        if not isinstance(enabled, bool):
            raise ValueError("Укажите, включён ли источник.")
        result[key if key in SOURCE_LABELS else _domain(key)] = enabled
    storage["sources"] = result


def sources_reset(storage):
    storage.pop("sources", None)


def wishes_read(storage):
    return storage.get("wishes", "")


def source_id(key):
    # Widget IDs should not look like dotted form paths. Domain labels cannot contain "_".
    return "source_" + key.replace(".", "_")


def widget_values(storage):
    selected = sources_read(storage)
    return {"wishes": wishes_read(storage),
            "domains": [key for key in selected if key not in SOURCE_LABELS],
            **{source_id(key): enabled for key, enabled in selected.items()}}


def widget_save(storage, values):
    """Merge a partial form. Removing a tag drops its switch, even if submitted together."""
    wishes = values.get("wishes", wishes_read(storage))
    if not isinstance(wishes, str):
        raise ValueError("Пожелания к отчёту должны быть текстом.")
    selected = sources_read(storage)
    if values.get("reset_sources"):
        sources_reset(storage)
    elif "domains" in values or any(source_id(key) in values for key in selected):
        domains = values.get("domains", [key for key in selected if key not in SOURCE_LABELS])
        if not isinstance(domains, list):
            raise ValueError("Нужен список доменов.")
        keys = [*SOURCE_LABELS, *(_domain(domain) for domain in domains)]
        sources_save(storage, {key: values.get(source_id(key), selected.get(key, True)) for key in keys})
    if wishes.strip():
        storage["wishes"] = wishes.strip()
    else:
        storage.pop("wishes", None)
