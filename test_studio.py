import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch
import studio


class Editor(unittest.TestCase):
    def test_edit(self):
        def fake(folder, voice, i, row):
            with wave.open(str(studio.recording(folder, i, row)), 'wb') as out:
                out.setparams((1, 2, 24000, 0, 'NONE', ''))
                out.writeframes(bytes([1, 0]))
        with tempfile.TemporaryDirectory() as root, patch.object(studio, 'OUT', Path(root)), patch.object(studio, 'generate', side_effect=fake) as gen:
            args = dict(book='demo.fb2', voice=studio.VOICES[0], chapter=1)
            data = studio.open_chapter(args)
            data = studio.api('generate', data)
            self.assertEqual(gen.call_count, 2)
            sibling = data['rows'][1]['audio']
            data['rows'][0].update(text='У́тро', gap=500)
            data = studio.api('save', data)
            self.assertIsNone(data['rows'][0]['audio'])
            self.assertFalse(data['compiled'])
            self.assertEqual(data['rows'][1]['audio'], sibling)
            data = studio.api('generate', dict(data, index=0))
            self.assertEqual(gen.call_count, 3)
            self.assertEqual(studio.open_chapter(args), data)
            data['rows'][0]['gap'] = 250
            data = studio.api('generate', studio.api('save', data))
            self.assertEqual(gen.call_count, 3)
            with wave.open(str(Path(root)/data['id']/'chapter.wav')) as wav:
                self.assertEqual(wav.getnframes(), 6002)
