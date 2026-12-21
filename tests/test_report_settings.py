# SPDX-License-Identifier: AGPL-3.0-only
import json
import unittest

from knit.report.settings import (ModelChoice, read, reset, save, source_id, sources_read,
                                  sources_reset, sources_save, unknown, widget_save,
                                  widget_values, wishes_read)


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


class SearchSettings(unittest.TestCase):
    def test_defaults_disable_everything_and_reset(self):
        data = {"assistant": "mimo", "wishes": "Сделай обзор"}
        before = data.copy()
        expected = dict.fromkeys(["web", "arxiv", "openalex", "europepmc"], True)
        self.assertEqual(sources_read(data), expected)
        self.assertEqual(data, before)
        sources_save(data, {})
        self.assertFalse(any(sources_read(data).values()))
        sources_reset(data)
        self.assertEqual(data, before)
        self.assertEqual(sources_read(data), expected)

    def test_custom_sources_roundtrip_and_remove(self):
        data = {}
        values = widget_values(data)
        values.update(source_web=False, domains=["Nature.COM.", "nature.com", "пример.рф"],
                      wishes="  Главное сначала.\nБез жаргона. ")
        widget_save(data, values)
        data = json.loads(json.dumps(data))
        form = widget_values(data)
        self.assertEqual(form["domains"], ["nature.com", "xn--e1afmkfd.xn--p1ai"])
        self.assertTrue(form[source_id("nature.com")])
        self.assertFalse(form["source_web"])
        self.assertEqual(form["wishes"], "Главное сначала.\nБез жаргона.")
        form[source_id("nature.com")] = False
        form["domains"] = ["nature.com"]
        widget_save(data, form)
        self.assertFalse(sources_read(data)["nature.com"])
        self.assertNotIn("xn--e1afmkfd.xn--p1ai", sources_read(data))
        widget_save(data, {"wishes": " "})
        self.assertEqual(wishes_read(data), "")
        self.assertFalse(sources_read(data)["nature.com"])

    def test_invalid_site_or_switch_leaves_form_unchanged(self):
        data = {"wishes": "Пример", "assistant": "test"}
        for bad in ["localhost", "a.internal", "a.local", "a.localhost", "127.0.0.1",
                    "::1", "https://x.org", "x.org/path", "x.org:80", "-x.org", "x..org", "", None]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                widget_save(data, {"domains": ["x.org", bad], "wishes": "Новое"})
        with self.assertRaises(ValueError):
            widget_save(data, {"source_web": "false"})
        self.assertEqual(data, {"wishes": "Пример", "assistant": "test"})

    def test_model_reset_and_partial_widget_updates_are_independent(self):
        data = {}
        widget_save(data, {"wishes": "Подробно", "source_web": False})
        self.assertFalse(sources_read(data)["web"])
        self.assertTrue(sources_read(data)["arxiv"])
        old = data.copy()
        save(data, "x", "y")
        reset(data)
        self.assertEqual(data, old)
        widget_save(data, {"reset_sources": True})
        self.assertEqual(data, {"wishes": "Подробно"})
