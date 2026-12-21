# SPDX-License-Identifier: AGPL-3.0-only
import unittest

from knit.report.settings import ModelChoice, read, reset, save, unknown


class ModelSettings(unittest.TestCase):
    def test_defaults_are_resolved_at_read_time(self):
        storage = {}
        self.assertEqual(read(storage, "mimo"), ModelChoice("mimo", "mimo", True))
        self.assertEqual(storage, {})

    def test_separate_models_survive_reopening_storage(self):
        storage = {}
        save(storage, " assistant-v2 ", " vendor/editor:free ")
        self.assertEqual(storage, {"assistant": "assistant-v2", "editor": "vendor/editor:free"})
        self.assertEqual(read(dict(storage), "mimo"),
                         ModelChoice("assistant-v2", "vendor/editor:free", False))

    def test_explicit_same_id_is_distinct_from_following(self):
        storage = {}
        save(storage, "other", "other")
        self.assertFalse(read(storage, "mimo").follow_assistant)
        save(storage, "new")
        self.assertEqual(read(storage, "mimo"), ModelChoice("new", "new", True))
        self.assertNotIn("editor", storage)
        save(storage, "new", "custom")
        save(storage, "third", "  ")
        self.assertEqual(read(storage, "mimo"), ModelChoice("third", "third", True))

    def test_reset_preserves_unrelated_preferences(self):
        storage = {"k": "3"}
        save(storage, "other", "custom")
        reset(storage)
        reset(storage)
        self.assertEqual(storage, {"k": "3"})
        self.assertEqual(read(storage, "new-default"), ModelChoice("new-default", "new-default", True))

    def test_manual_unknown_id_is_allowed(self):
        models = ["mimo", "vendor/model"]
        self.assertFalse(unknown(" vendor/model ", models))
        self.assertTrue(unknown("vendor/model-v2", models))
        self.assertTrue(unknown("vendor/Model", models))
        storage = {}
        save(storage, "vendor/model-v2")
        self.assertEqual(read(storage, "mimo").assistant, "vendor/model-v2")

    def test_blank_assistant_keeps_previous_choice(self):
        storage = {"assistant": "other", "editor": "custom"}
        with self.assertRaises(ValueError):
            save(storage, "  ")
        self.assertEqual(storage, {"assistant": "other", "editor": "custom"})
