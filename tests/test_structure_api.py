from studio_app import api, projects, runtime
from tests.test_queue_resume import QueueCase, wav


class StructureAPI(QueueCase):
    def edit(self, state):
        return api.dispatch("structure", dict(state, command=dict(kind="duplicate", indices=[0])))

    def test_locked_version(self):
        for mapping, value in [(runtime.pending_runs, [1]), (runtime.batches, {"assembly": "queued"})]:
            mapping[self.key] = value
            try:
                with self.assertRaises(ValueError):
                    self.edit(self.state)
            finally:
                mapping.pop(self.key)
        changed = self.edit(self.state)
        for action in ("structure", "undo", "save", "choose-take"):
            with self.assertRaises(ValueError):
                api.dispatch(action, self.state)
        self.assertEqual(projects.load(self.folder)["version"], changed["version"])

    def test_undo_redo(self):
        changed = self.edit(self.state)
        self.assertEqual(changed["undoDepth"], 1)
        copied = api.dispatch("checkpoint", changed)
        copied["rows"][-1]["text"] = "Новая строка."
        saved = api.dispatch("save", copied)
        path = projects.recording(self.folder, 1, saved["rows"][1])
        wav(path)
        with self.assertRaisesRegex(ValueError, "Более поздние"):
            api.dispatch("undo", saved)
        undone = api.dispatch("undo", dict(saved, confirmed=True))
        self.assertEqual(undone["rows"][-1]["text"], "Новая строка.")
        self.assertEqual(undone["redoDepth"], 1)
        redone = api.dispatch("redo", undone)
        self.assertEqual(redone["rows"][1]["audio"], path.name)
        branch = self.edit(api.dispatch("undo", redone))
        self.assertEqual(branch["redoDepth"], 0)
        with self.assertRaisesRegex(ValueError, "история"):
            api.dispatch("restore", branch)
        restored = api.dispatch("restore", dict(branch, allowLoss=True))
        self.assertEqual(restored["undoDepth"], 0)
        self.assertEqual(len(restored["rows"]), 3)
