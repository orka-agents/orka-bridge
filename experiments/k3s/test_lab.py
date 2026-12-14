import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from compression import zstd

import prepare
import sparse


class LabTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.disk = self.root / 'disk'
        self.archive = self.root / 'archive'
        self.copy = self.root / 'copy'
        size = patch.object(sparse, 'SIZE', 4 << 20)
        size.start()
        self.addCleanup(size.stop)

    def test_sparse_restore_matches_every_byte_and_refuses_overwrite(self):
        with self.disk.open('wb') as f:
            f.truncate(sparse.SIZE)
            for position in (1, 2**20 - 2, sparse.SIZE - 5):
                f.seek(position)
                f.write(b'hello')
        pin = sparse.pack(self.disk, self.archive)
        sparse.restore(self.archive, self.copy, pin)
        self.assertEqual(self.disk.read_bytes(), self.copy.read_bytes())
        with self.assertRaises(FileExistsError):
            sparse.restore(self.archive, self.copy, pin)
        self.assertEqual(self.disk.read_bytes(), self.copy.read_bytes())

    def test_empty_disk(self):
        with self.disk.open('wb') as f:
            f.truncate(sparse.SIZE)
        pin = sparse.pack(self.disk, self.archive)
        sparse.restore(self.archive, self.copy, pin)
        self.assertEqual(self.copy.read_bytes(), bytes(sparse.SIZE))

    def test_rejects_wrong_digest_before_creating_disk(self):
        self.archive.write_bytes(b'bad')
        with self.assertRaises(ValueError):
            sparse.restore(self.archive, self.copy, '0' * 64)
        self.assertFalse(self.copy.exists())
        with self.assertRaises(ValueError):
            prepare.checked(self.archive, '0' * 64)

    def test_rejects_malformed_extents_and_cleans_up(self):
        terminal = sparse.HEADER.pack(sparse.SIZE, 0)
        for record in (sparse.HEADER.pack(sparse.SIZE, 1) + b'x',
                       sparse.HEADER.pack(0, 1) + b'x' + sparse.HEADER.pack(0, 1) + b'y',
                       sparse.HEADER.pack(0, sparse.CHUNK + 1),
                       sparse.HEADER.pack(0, 2) + b'x', terminal + b'extra'):
            with self.subTest(record=record):
                data = zstd.compress(sparse.MAGIC + record)
                self.archive.write_bytes(data)
                with self.assertRaises(ValueError):
                    sparse.restore(self.archive, self.copy, hashlib.sha256(data).hexdigest())
                self.assertFalse(self.copy.exists())

    def test_rejects_wrong_raw_capacity(self):
        self.disk.write_bytes(b'wrong size')
        with self.assertRaises(ValueError):
            sparse.pack(self.disk, self.archive)
        self.assertFalse(self.archive.exists())

    def test_assembly_requires_disposable_mount(self):
        script = Path(__file__).with_name('assemble.sh')
        result = subprocess.run(['sh', script, self.root, self.archive, self.disk], check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(self.root.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
