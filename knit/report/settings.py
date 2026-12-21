# SPDX-License-Identifier: AGPL-3.0-only
"""Model choices shared across chats. The caller owns storage and transactions."""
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
