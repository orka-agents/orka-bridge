import hashlib
import io
import json
import sys
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from compression import zstd

import cold_boot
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

    def test_lab_disk_layouts(self):
        service, full = 512, 1536
        for n, result in [(service, (False, False)), (full, (True, False))]:
            self.assertEqual(cold_boot.stage_mode(io.BytesIO(bytes(n)), service, full), result)
        marker = b'bridge-lab-prebind-v1'.ljust(512, b'\0')
        disk = io.BytesIO(bytes(full) + marker)
        self.assertEqual(cold_boot.stage_mode(disk, service, full), (True, True))
        for case in [bytes(1), bytes(service) + marker, bytes(full + 512), bytes(full) + marker[:-1]]:
            with self.assertRaises(ValueError):
                cold_boot.stage_mode(io.BytesIO(case), service, full)

    def test_restart_rejects_stale_and_absent_pods(self):
        def status(ident):
            return json.dumps(dict(containers=[dict(id=ident, state='CONTAINER_RUNNING')])).encode()
        def pods(*args):
            return json.dumps(dict(items=[
                dict(metadata=dict(name=name + '-1'), status=dict(containerStatuses=[
                    dict(ready=True, containerID='containerd://' + name)]))
                for ns, name in cold_boot.ROLLOUTS if ns == args[1]])).encode()
        current = json.dumps(dict(containers=[dict(id=name, state='CONTAINER_RUNNING')
                                              for _, name in cold_boot.ROLLOUTS])).encode()
        with patch.object(cold_boot, 'run', return_value=current) as runtime, patch.object(cold_boot, 'kube') as kube:
            kube.return_value = b'{}'
            self.assertFalse(cold_boot.current_workloads())
            kube.side_effect = pods
            self.assertTrue(cold_boot.current_workloads())
            runtime.return_value = status('stale')
            self.assertFalse(cold_boot.current_workloads())

    def test_prebound_claims_match_volumes(self):
        with patch.object(cold_boot, 'DATA', self.root), patch.object(cold_boot, 'mark'), \
                patch.object(cold_boot.os, 'chown'), patch.object(cold_boot, 'run') as run:
            cold_boot.prepare_storage()
        objects = json.loads((self.root / 'local-volumes.json').read_bytes())['items']
        volumes = {p['metadata']['name']: p['spec'] for p in objects if p['kind'] == 'PersistentVolume'}
        claims = [p for p in objects if p['kind'] == 'PersistentVolumeClaim']
        self.assertEqual(len(volumes), 2)
        self.assertEqual(len(claims), 2)
        for claim in claims:
            volume = volumes[claim['spec']['volumeName']]
            self.assertEqual(claim['metadata']['name'], volume['claimRef']['name'])
            self.assertEqual(claim['metadata']['namespace'], volume['claimRef']['namespace'])
            self.assertEqual(claim['spec']['resources']['requests'], volume['capacity'])
            self.assertTrue(Path(volume['local']['path']).is_dir())
        run.assert_called_once()

    def test_renderer_only_changes_controller_readiness(self):
        payload = """# Source: orka/templates/deployment.yaml
          readinessProbe:
            httpGet:
              path: /readyz
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            periodSeconds: 10
---
          readinessProbe:
            periodSeconds: 10
"""
        with patch.object(cold_boot, 'DATA', self.root):
            renderer = cold_boot.faster_checks()[-1]
        def render(content):
            return subprocess.run([sys.executable, renderer], input=content, text=True, capture_output=True)
        result = render(payload)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, payload.replace('Seconds: 5', 'Seconds: 1', 1)
                         .replace('Seconds: 10', 'Seconds: 1', 1))
        for value in ('/readyz', 'initialDelaySeconds: 5', 'periodSeconds: 10', 'deployment.yaml'):
            self.assertNotEqual(render(payload.replace(value, 'changed', 1)).returncode, 0)

    def test_assembly_requires_disposable_mount(self):
        script = Path(__file__).with_name('assemble.sh')
        result = subprocess.run(['sh', script, self.root, self.archive, self.disk], check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(self.root.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
