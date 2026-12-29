import unittest
from copy import deepcopy

from studio_app.normalization_diff import compare, resolve


def rows(*texts):
    return [{"text": t, "gap": 0} for t in texts]


def project(*texts, blocks=None):
    original = rows(*texts)
    return dict(
        rows=deepcopy(original),
        normalization=dict(rows=original, ranges=blocks),
    )


def accept(change, **choice):
    return {change["id"]: choice or {"mode": "replace"}}


class NormalizationDiffTests(unittest.TestCase):
    def test_three_way(self):
        for base, work, new, kind in [
            ("а", "а", "б", "replace"),
            ("а", "б", "а", None),
            ("а", "б", "в", "conflict"),
            (None, "б", "в", "unknown"),
            ("а", "б", "б", None),
        ]:
            with self.subTest(base=base, work=work, new=new):
                state = project(base) if base else {"checkpoint": rows("а")}
                state["rows"] = rows(work)
                changes = compare(state, rows(new), None)
                if kind:
                    change, = changes
                    self.assertEqual(change["kind"], kind)
                    self.assertEqual(change["selected"], kind == "replace")
                    self.assertEqual(change["before"], rows(base) if base else None)
                else:
                    self.assertEqual(changes, [])

    def test_partial_repeat(self):
        state = project("раз", "два", blocks=[0, 1])
        state["rows"][0].update(speaker="Мария", slot=15, spoken="ра́з")
        fresh = rows("один", "второй")
        first, second = compare(state, fresh, [0, 1])
        result = resolve(state, [first, second], accept(first))
        self.assertEqual(result["rows"][0], dict(fresh[0], speaker="Мария", slot=15))
        self.assertEqual(result["rows"][1]["slot"], 1)
        self.assertEqual(state["rows"][0]["text"], "раз")
        remaining, = compare(result, fresh, [0, 1])
        self.assertEqual(remaining["working"], [dict(text="два", gap=0, slot=1)])

    def test_repeated_split(self):
        state = project("Да", "раз два", "Да", blocks=[1, 2, 3])
        fresh = rows("Да", "раз", "два", "Да")
        change, = compare(state, fresh, [1, 2, 2, 3])
        self.assertFalse(change["selected"])
        result = resolve(state, [change], accept(change))
        self.assertEqual([r.get("slot") for r in result["rows"]], [0, None, None, 2])
        self.assertEqual(compare(result, fresh, [1, 2, 2, 3]), [])

    def test_ambiguous_without_blocks(self):
        state = project("начало", "да", "да", "конец")
        change, = compare(state, rows("начало", "да", "конец"), None)
        self.assertEqual((change["start"], change["end"]), (1, 3))
        self.assertFalse(change["selected"])

    def test_scene_gap(self):
        for fields in [dict(scene_after=True), dict(gap=350), dict(spoken="ле́с")]:
            fresh = rows("лес", "поле")
            fresh[0].update(fields)
            change, = compare(project("лес", "поле"), fresh, None)
            self.assertTrue(change["selected"])
            self.assertEqual(change["working"], rows("лес"))

    def test_repeated_pause_preserves_slots(self):
        state = project("Да", "Да", blocks=[1, 1])
        fresh = rows("Да", "Да")
        fresh[0]["gap"] = 200
        change, = compare(state, fresh, [1, 1])
        self.assertEqual((change["start"], change["end"]), (0, 1))
        result = resolve(state, [change], accept(change))
        self.assertEqual([r["slot"] for r in result["rows"]], [0, 1])

    def test_manual_result(self):
        state = project("1 2")
        for fresh in [rows("один два"), rows("один", "два"), []]:
            change, = compare(state, fresh, None)
            result = resolve(state, [change], accept(change, mode="edit", texts=["раз два"]))
            self.assertEqual(result["rows"][0]["text"], "раз два")
            self.assertEqual(compare(result, fresh, None), [])
            for invalid in [[], [" "], ["а" * 241], ["а", "б"]]:
                with self.assertRaises(ValueError):
                    resolve(state, [change], accept(change, mode="edit", texts=invalid))

    def test_structural_replace(self):
        for fresh in [rows("раз", "ещё", "два"), rows("два"), rows("оба")]:
            state = project("раз", "два")
            change, = compare(state, fresh, None)
            result = resolve(state, [change], accept(change))
            self.assertEqual(compare(result, fresh, None), [])
            self.assertEqual([r["text"] for r in result["rows"]], [r["text"] for r in fresh])

    def test_merged_base(self):
        state = project("раз два", "три")
        state["normalization"]["rows"][0] = {"parts": rows("раз", "два")}
        self.assertEqual(compare(state, rows("раз", "два", "три"), None), [])
        change, = compare(state, rows("раз", "второй", "три"), None)
        self.assertEqual(change["before"], rows("раз", "два"))
        self.assertEqual(change["kind"], "conflict")
        state["normalization"]["rows"][0] = {"parts": []}
        self.assertEqual(compare(state, rows("три"), None), [])

    def test_merge_manual_keep_boundaries(self):
        state = project("Море", "океан", "лес")
        fresh = rows("Море-океан", "лес")
        change, = compare(state, fresh, None)
        choice = accept(change, mode="edit", texts=["Море-", "океан"])
        result = resolve(state, [change], choice)
        self.assertEqual(compare(result, fresh, None), [])
        self.assertEqual([r["slot"] for r in result["rows"]], [0, 1, 2])

    def test_reject_empty_and_invalid_choice(self):
        state = project("текст")
        change, = compare(state, [], None)
        for choice in [accept(change), {"x": {"mode": "keep"}}, accept(change, mode="replace", texts=["б"])]:
            with self.assertRaises(ValueError):
                resolve(state, [change], choice)

    def test_manual_origins(self):
        from studio_app.structure import edit_state

        for cmd in [
            dict(kind="split", indices=[0], offset=3),
            dict(kind="insert", indices=[0], side="after", text="Вставка"),
            dict(kind="duplicate", indices=[0]),
            dict(kind="delete", indices=[0]),
            dict(kind="merge", indices=[0, 1]),
        ]:
            with self.subTest(kind=cmd["kind"]):
                state = project("раз два", "три", "четыре", blocks=[0, 1, 2])
                edited = edit_state(state, cmd)
                fresh = rows("раз два", "три", "четыре")
                self.assertEqual(compare(edited, fresh, [0, 1, 2]), [])
                fresh[-1]["text"] = "четвёртый"
                change, = compare(edited, fresh, [0, 1, 2])
                self.assertTrue(change["selected"])
                result = resolve(edited, [change], accept(change))
                self.assertEqual([r["text"] for r in result["rows"][:-1]],
                                 [r["text"] for r in edited["rows"][:-1]])
                self.assertEqual(compare(result, fresh, [0, 1, 2]), [])
                if cmd["kind"] in ("split", "delete", "merge"):
                    fresh[0]["text"] = "начало"
                    conflict, = compare(result, fresh, [0, 1, 2])
                    self.assertEqual(conflict["kind"], "conflict")
                    self.assertFalse(conflict["selected"])
                    accepted = resolve(result, [conflict], accept(conflict))
                    self.assertEqual(compare(accepted, fresh, [0, 1, 2]), [])
