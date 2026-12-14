import hashlib
import io
import json
import struct
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import live_desktop as desktop
import live_guest as guest


class Fragmented(io.BytesIO):
    def read(self, n=-1):
        return super().read(min(n, 3))

    def write(self, data):
        return super().write(data[:4])


class Live(unittest.TestCase):
    def test_fragmented_frames(self):
        buf = Fragmented()
        value = dict(op='run', prompt='Where is the “bridge”?', model='apple-local')
        guest.send(buf, value)
        buf.seek(0)
        self.assertEqual(guest.receive(buf), value)

    def test_bounds(self):
        for n in (0, 65537):
            with self.assertRaises(ValueError):
                guest.receive(io.BytesIO(struct.pack('>I', n)))
        with self.assertRaises(ConnectionError):
            guest.receive(io.BytesIO(struct.pack('>I', 6) + b'abc'))
        with self.assertRaises(ValueError):
            guest.send(io.BytesIO(), {'answer': 'x' * 65537})

    def test_only_expected_user_content(self):
        self.assertTrue(guest.mentions([{'text': 'the "bridge"'}], 'the "bridge"'))
        self.assertTrue(guest.mentions('Line 1\nLine 2', 'Line 1\nLine 2'))
        self.assertFalse(guest.mentions([{'text': 'unrelated'}], 'bridge'))
        self.assertFalse(guest.mentions({'text': 'bridge'}, 'bridge'))

    def test_request_mismatch_never_invokes_inference(self):
        for model, digest in [('other', hashlib.sha256(b'hello').hexdigest()), ('apple-local', 'a' * 64)]:
            with (patch.object(desktop, 'send'), patch.object(desktop, 'local') as local,
                  patch.object(desktop, 'receive', return_value=dict(op='infer', model=model, digest=digest))):
                with self.assertRaises(ValueError):
                    desktop.perform(None, 'apple-local', 'hello')
                local.assert_not_called()

    def test_model_success_alone_is_not_task_success(self):
        request = dict(op='infer', model='apple-local', digest=hashlib.sha256(b'x').hexdigest())
        with (patch.object(desktop, 'send'), patch.object(desktop, 'local', return_value='ok'),
              patch.object(desktop, 'receive', side_effect=[request, {'op': 'failed'}]),
              patch.object(desktop, 'emit') as emit):
            desktop.perform(None, 'apple-local', 'x')
            emit.assert_called_with(event='error', reason='task')

    def test_only_healthy_restored_state_is_admitted(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            manifest = home / 'progress.json'
            manifest.write_text('{"parts":{}}')
            pin = hashlib.sha256(manifest.read_bytes()).hexdigest()
            record = home / 'identity.json'
            record.write_text(json.dumps(dict(id='11111111-1111-4111-8111-111111111111', profile='wrong')))
            with patch.object(desktop, 'HERE', home), patch.object(desktop.macos, 'session') as session:
                with self.assertRaisesRegex(ValueError, 'preserve'):
                    desktop.run(home, pin)
                session.assert_not_called()
                self.assertTrue(record.exists())

    def test_disallow_symlink_data_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            link = root / 'test'
            link.symlink_to(root)
            with self.assertRaisesRegex(ValueError, 'unsafe'):
                desktop.run(link, 'invalid')
