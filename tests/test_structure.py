from copy import deepcopy
from unittest import TestCase

from studio_app import structure


class StructureTests(TestCase):
    def setUp(self):
        self.rows = [
            dict(text="Начало", gap=200, origin=[0], speaker="А"),
            dict(text="Да! Потом", gap=900, scene_after=True, origin=[1], speaker="Б"),
            dict(text="Конец", gap=0, origin=[2], slot=17),
        ]

    def edit(self, kind, indices, **kwargs):
        before = deepcopy(self.rows)
        try:
            return structure.edit_rows(self.rows, dict(kind=kind, indices=indices, **kwargs))
        finally:
            self.assertEqual(self.rows, before)

    def test_edit_rows(self):
        split = self.edit("split", [1], offset=3)
        self.assertEqual([r["gap"] for r in split], [200, 220, 900, 0])
        self.assertNotIn("scene_after", split[1])
        self.assertTrue(split[2]["scene_after"])
        self.assertEqual([r["speaker"] for r in split[1:3]], ["Б", "Б"])
        self.assertEqual(split[-1]["slot"], 17)
        duplicate = self.edit("duplicate", [1])[2]
        self.assertEqual(duplicate["gap"], 900)
        self.assertNotIn("scene_after", duplicate)
        self.assertNotIn("slot", duplicate)
        for i, side, pos in [(0, "before", 0), (2, "after", -1)]:
            row = self.edit("insert", [i], side=side, text="я"*240)[pos]
            self.assertEqual(row["text"], "я"*240)
            self.assertEqual(row["origin"], [])
        merged = self.edit("merge", [0, 1])[0]
        self.assertEqual(merged["text"], "Начало. Да! Потом")
        self.assertEqual(merged["origin"], [0, 1])
        self.assertEqual(merged["speaker"], "А")
        self.assertTrue(merged["scene_after"])
        remaining = self.edit("delete", [1])
        self.assertTrue(remaining[0]["scene_after"])
        self.assertEqual(remaining[-1]["slot"], 17)
        self.assertNotIn("scene_after", self.edit("delete", [0, 2])[0])
        for kind, indices, extra in [
            ("insert", [0], dict(side="before", text="я"*241)),
            ("insert", [0], dict(side="after", text="  ")),
            ("split", [0], dict(offset=0)), ("split", [0], dict(offset=6)),
            ("delete", [0, 1, 2], {}), ("merge", [0, 2], {}),
            ("delete", [1, 1], {}), ("delete", [True], {}),
            ("duplicate", [-1], {}), ("duplicate", [3], {}),
        ]:
            with self.subTest(kind=kind, indices=indices), self.assertRaises(ValueError):
                self.edit(kind, indices, **extra)

    def test_utf16_split(self):
        self.rows[0]["text"] = "😀 ма́ма"
        parts = self.edit("split", [0], offset=3)
        self.assertEqual([r["text"] for r in parts[:2]], ["😀", "ма́ма"])
        for offset in (1, 5, -1, 99, True):
            with self.assertRaises(ValueError):
                self.edit("split", [0], offset=offset)

    def test_deleted_origins(self):
        state = dict(rows=self.rows, normalization=dict(rows=deepcopy(self.rows)))
        result = structure.edit_state(state, dict(kind="delete", indices=[0, 2]))
        self.assertEqual(result["deletedOrigins"], [0, 2])
        self.assertEqual(len(state["rows"]), 3)

    def test_equal_length_does_not_restore_alignment(self):
        state = dict(rows=self.rows, normalization=dict(rows=deepcopy(self.rows)))
        deleted = structure.edit_state(state, dict(kind="delete", indices=[1]))
        inserted = structure.edit_state(deleted, dict(kind="insert", indices=[0],
                                                     side="before", text="Вступление"))
        merged = structure.edit_state(inserted, dict(kind="merge", indices=[0, 1]))
        self.assertEqual(merged["normalization"], state["normalization"])
        self.assertEqual(merged["rows"][0]["origin"], [0])
        self.assertNotIn("between", merged["rows"][0])
