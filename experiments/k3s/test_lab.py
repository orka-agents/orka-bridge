import hashlib
import io
import json
import struct
import sys
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from compression import zstd

import appliance
import cold_boot
import delivery
import macos
import slim
import prepare
import snapshot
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
        marker = b'bridge-lab-prebind-v1'.ljust(512, b'\0')
        for n, mode in [(service, 'service'), (full, 'full')]:
            disk = io.BytesIO(bytes(n) + marker)
            self.assertEqual(cold_boot.stage_mode(disk, service, full), (mode, False))
        for mode in ['full', 'service', 'general', 'ai']:
            stream = ('bridge-stream-' + mode).encode().ljust(512, b'\0')
            disk = io.BytesIO(bytes(full) + stream)
            self.assertEqual(cold_boot.stage_mode(disk, service, full), (mode, True))
        for case in [bytes(1), bytes(service), bytes(full), bytes(full + 512), bytes(full) + marker[:-1],
                     bytes(service) + stream, bytes(full) + b'bridge-stream-unknown'.ljust(512, b'\0')]:
            with self.assertRaises(ValueError):
                cold_boot.stage_mode(io.BytesIO(case), service, full)

    def test_archive_plan_matches_guest_and_skips_other_worker(self):
        rows = [dict(name=n, stage='service' if n in prepare.SERVICES else 'worker')
                for n in prepare.SERVICES + prepare.WORKERS]
        for lazy in (None, 'general', 'ai'):
            selected = list(delivery.ranges('services', 'workers', lazy))
            self.assertEqual([r[1] for r in selected],
                             [r['name'] for r in cold_boot.selection(rows, lazy or 'full')])
            if lazy:
                self.assertEqual(len(selected), 6)
                self.assertIn(lazy + '-worker', [r[1] for r in selected])
                self.assertEqual(selected[3][2], 91340800)
        services = list(delivery.ranges('services', None, None))
        self.assertEqual([r[1] for r in services], list(prepare.SERVICES))
        with self.assertRaises(ValueError):
            list(delivery.ranges('services', None, 'general'))

    def test_no_worker_requests_until_service_gate(self):
        from types import SimpleNamespace
        from concurrent.futures import ThreadPoolExecutor
        args = SimpleNamespace(base=self.disk, service='service', worker='worker', lazy='ai', rate_mbps=100)
        self.disk.touch()
        channel = Mock()
        channel.recv.side_effect = [b'D', b'D', b'X']
        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(delivery.Pipeline, 'load', return_value=1) as load:
            plan = delivery.Pipeline(self.root, args, pool, 0)
            plan.begin('ai')
            with self.assertRaises(RuntimeError):
                plan.transfer(channel)
        self.assertEqual([call.args[0][0] for call in load.call_args_list], ['service', 'service'])
        self.assertEqual(channel.sendall.call_count, 2)

    def test_http_range_validates_length_offset_and_hash(self):
        self.disk.write_bytes(b'hello world')
        expected = hashlib.sha256(b'world').hexdigest()
        result = delivery.download(self.disk, self.copy, 100, 6, 5, expected)
        self.assertEqual(result.read_bytes(), b'world')
        with self.assertRaises(ValueError):
            delivery.download(self.disk, self.archive, 100, 5, 5, expected)
        with self.assertRaises(ValueError):
            delivery.download(self.disk, self.root / 'truncated', 100, 6, 6, expected)

    def test_import_rejects_wrong_marker_and_corrupt_archive(self):
        row = dict(name='image', stage='service', bytes=4, sha256=hashlib.sha256(b'data').hexdigest())
        pool = Mock()
        source = Mock()
        source.write.return_value = 1
        source.read.return_value = b'X'
        with self.assertRaises(ConnectionError):
            cold_boot.imports(pool, source, [row], 'service', True, Mock())
        pool.submit.assert_not_called()
        with patch.object(cold_boot, 'DATA', self.root):
            for index, payload in enumerate((b'dat', b'bad!', b'data')):
                row['name'] = 'archive' + str(index)
                if index == 2:
                    result = cold_boot.receive(io.BytesIO(payload), row)
                    self.assertEqual(result[0].read_bytes(), b'data')
                else:
                    with self.assertRaises(ValueError):
                        cold_boot.receive(io.BytesIO(payload), row)

    def test_boot_header_bounds_and_arm_signature(self):
        with patch.object(appliance, 'SIZE', 1024), patch.object(appliance, 'BOOT', 512):
            def boot(tag, size, signature):
                header = appliance.HEADER.pack(tag, size, 2)
                self.disk.write_bytes((bytes(512) + header + bytes(56) + signature + b'rd').ljust(1024, b'\0'))
                appliance.extract_boot(self.disk, self.root)
            for args in [(b'BADMAGIC', 60, b'ARMd'), (appliance.MAGIC, 512, b'ARMd'), (appliance.MAGIC, 60, b'nope')]:
                with self.assertRaises(ValueError):
                    boot(*args)
                self.assertFalse((self.root / 'kernel').exists())
            boot(appliance.MAGIC, 60, b'ARMd')
            self.assertEqual((self.root / 'initrd').read_bytes(), b'rd')
            with self.assertRaises(FileExistsError):
                boot(appliance.MAGIC, 60, b'ARMd')

    def test_slim_rejects_unpinned_input_and_wrong_architecture(self):
        (self.root / 'images.json').write_bytes(b'[]')
        with self.assertRaises(ValueError):
            slim.build(self.root, self.copy, 'unused')
        self.assertFalse(self.copy.exists())
        with self.assertRaises(ValueError):
            slim.strip_elf(b'\x7fELF\x02\x01' + bytes(30), 'unused', self.root)

    def live_sample(self):
        ready = [dict(type='Ready', status='True')]
        node = dict(kind='Node', metadata=dict(name='bridge-lab'),
                    status=dict(conditions=ready, nodeInfo=dict(bootID='current')))
        items = [node]
        for name in ('orka-api-store', 'orka-api-workspace-publisher'):
            items.append(dict(kind='PersistentVolumeClaim', metadata=dict(namespace=cold_boot.NS, name=name),
                              status=dict(phase='Bound')))
        active = set()
        for namespace, prefix in cold_boot.ROLLOUTS:
            active.add(prefix)
            meta = dict(namespace=namespace, name=prefix, generation=2)
            status = dict(observedGeneration=2, replicas=1, updatedReplicas=1, readyReplicas=1, availableReplicas=1)
            items.append(dict(kind='Deployment', metadata=meta, status=status, spec=dict(replicas=1)))
            containers = [dict(ready=True, containerID='containerd://' + prefix)]
            items.append(dict(kind='Pod', metadata=dict(namespace=namespace, name=prefix + '-abc'),
                              status=dict(phase='Running', conditions=ready, containerStatuses=containers),
                              spec=dict(containers=[dict(name=prefix)])))
        return items, active

    def test_restart_rejects_stale_and_absent_pods(self):
        resources, active = self.live_sample()
        check = cold_boot.resources_live
        self.assertTrue(check('current', resources, active))
        self.assertFalse(check('older', resources, active))
        self.assertFalse(check('current', resources, {'stale'}))
        for idx in range(len(resources)):
            self.assertFalse(check('current', resources[:idx] + resources[idx+1:], active))
        for mutate in (
                lambda items: items[-2]['status'].update(observedGeneration=1),
                lambda items: items[-2]['status'].update(updatedReplicas=0),
                lambda items: items[-2]['status'].update(availableReplicas=0),
                lambda items: items[-1]['status'].update(phase='Pending'),
                lambda items: items[-1]['status'].update(conditions=[]),
                lambda items: items[-1]['status']['containerStatuses'][0].update(ready=False),
                lambda items: items[-1]['metadata'].update(deletionTimestamp='now'),
                lambda items: items[-1]['spec']['containers'].append(dict(name='unexpected')),
                lambda items: items[0]['status'].update(conditions=[]),
                lambda items: items[1]['status'].update(phase='Pending')):
            resources, active = self.live_sample()
            mutate(resources)
            self.assertFalse(check('current', resources, active))

    def test_live_image_id_and_digest_must_match_the_same_image(self):
        rows = [dict(reference='a@one', config='sha256:one'), dict(reference='b@two', config='sha256:two')]
        actual = [dict(id=r['config'], repoDigests=[r['reference']]) for r in rows]
        with patch.object(cold_boot, 'run') as run:
            run.return_value = json.dumps(dict(images=actual)).encode()
            self.assertTrue(cold_boot.images_live(rows))
            for images in [[], actual[1:], [dict(id='wrong', repoDigests=['a@one']), actual[1]],
                           [dict(id='sha256:one', repoDigests=['b@two']), actual[1]]]:
                run.return_value = json.dumps(dict(images=images)).encode()
                self.assertFalse(cold_boot.images_live(rows))

    def test_live_round_fails_on_unhealthy_cluster_or_orka(self):
        from concurrent.futures import ThreadPoolExecutor
        resources, active = self.live_sample()
        pods = [dict(id=key, state='CONTAINER_RUNNING') for key in active]
        with ThreadPoolExecutor(max_workers=5) as pool, patch.object(cold_boot, 'kube') as kube, \
                patch.object(cold_boot, 'run', return_value=json.dumps(dict(containers=pods)).encode()), \
                patch.object(cold_boot, 'images_live') as images, patch.object(cold_boot, 'orka_ready') as api:
            for ready, serving, pinned in [(True, True, True), (False, True, True), (True, False, True), (True, True, False)]:
                def read(*args):
                    if '--raw=/readyz' in args:
                        return b'ok' if ready else b'unhealthy'
                    return json.dumps(dict(items=resources)).encode()
                kube.side_effect = read
                images.return_value = pinned
                api.return_value = serving
                self.assertEqual(cold_boot.live_round(pool, 'current', []), ready and serving and pinned)

    def test_profile_contains_no_generated_material_and_boot_values_are_unique(self):
        def template():
            objects = [dict(kind='Secret', metadata=dict(name=name), stringData={k: 'x'*64 for k in keys})
                       for name, keys in cold_boot.FIELDS.items()]
            objects.extend(dict(kind='Deployment', metadata=dict(name=name))
                           for ns, name in cold_boot.ROLLOUTS if ns == cold_boot.NS)
            objects.extend(dict(kind='PersistentVolumeClaim', metadata=dict(name=name))
                           for name in ('orka-api-store', 'orka-api-workspace-publisher'))
            objects.extend(dict(kind='ConfigMap', metadata=dict(name=str(n))) for n in range(95-len(objects)))
            return objects
        objects = template()
        plan = cold_boot.compile_plan(objects)
        self.assertEqual(len(plan), 93)
        self.assertNotIn('stringData', json.dumps(plan))
        self.assertNotIn('x'*64, json.dumps(plan))
        def boot():
            fresh = cold_boot.hydrate(json.loads(json.dumps(plan)))['items']
            self.assertTrue(all(obj['metadata']['namespace'] == cold_boot.NS for obj in fresh if obj['kind']=='Secret'))
            return [v for obj in fresh for v in obj.get('stringData', {}).values()]
        values = boot() + boot()
        self.assertEqual(len(set(values)), 8)
        self.assertTrue(all(len(v) == 64 and v.isalnum() for v in values))
        for key in ['stringData', 'data']:
            bad = template()
            bad[0][key] = dict(unknown='x')
            with self.assertRaises(ValueError):
                cold_boot.compile_plan(bad)
        plan[0]['data'] = dict(unexpected='x')
        with self.assertRaises(ValueError):
            cold_boot.hydrate(plan)

    def test_profile_refuses_unshipped_commands(self):
        doc = dict(kind='Deployment', metadata=dict(name='unavailable'), spec=dict(command=['/compat-router']))
        with self.assertRaisesRegex(ValueError, 'extra roles'):
            cold_boot.compile_plan([doc])

    def test_compact_inputs_are_checked_before_writing(self):
        import compact
        import dns_image
        (self.root / 'images.json').write_bytes(b'[]')
        with self.assertRaises(ValueError):
            compact.build(self.root, self.copy)
        with self.assertRaises(ValueError):
            list(compact.dependencies(b'wrong-architecture'))
        self.disk.write_bytes(b'not-coredns')
        with self.assertRaises(ValueError):
            dns_image.build(self.disk, self.archive, self.copy)
        self.assertFalse(self.copy.exists())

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

    def test_renderer_orders_the_publisher_and_preserves_health_endpoints(self):
        payload = """# Source: orka/templates/deployment.yaml
      containers:
        - name: controller
          readinessProbe:
            httpGet:
              path: /readyz
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            periodSeconds: 10
---
# Source: orka/templates/publisher-deployment.yaml
          readinessProbe:
            httpGet: {path: /v1/health, port: http}
          livenessProbe:
            httpGet: {path: /v1/health, port: http}
---
# Source: orka/templates/scm-egress-proxy-deployment.yaml
          readinessProbe:
            httpGet: {path: /readyz, port: http-proxy}
          livenessProbe:
            httpGet: {path: /healthz, port: http-proxy}
"""
        with patch.object(cold_boot, 'DATA', self.root):
            renderer = cold_boot.faster_checks()[-1]
        def render(content):
            return subprocess.run([sys.executable, renderer], input=content, text=True, capture_output=True)
        result = render(payload)
        self.assertEqual(result.returncode, 0)
        self.assertIn('initialDelaySeconds: 1\n', result.stdout)
        self.assertIn('initContainers:', result.stdout)
        self.assertIn('imagePullPolicy: Never', result.stdout)
        self.assertEqual(result.stdout.count('periodSeconds: 1\n'), 3)
        self.assertIn('livenessProbe:\n            periodSeconds: 10', result.stdout)
        for line in payload.splitlines():
            if 'path: ' in line:
                self.assertIn(line, result.stdout)
        for value in ('/readyz', 'initialDelaySeconds: 5', 'periodSeconds: 10', 'deployment.yaml',
                      '/v1/health', 'scm-egress-proxy-deployment', '      containers:'):
            self.assertNotEqual(render(payload.replace(value, 'changed', 1)).returncode, 0)

    def test_virtio_builder_requires_offline_mount(self):
        script = Path(__file__).with_name('virtio.sh')
        for root in [self.root, '/']:
            self.assertNotEqual(subprocess.run(['sh', script, root]).returncode, 0)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_snapshot_refuses_unexpected_native_source(self):
        with self.assertRaises(RuntimeError):
            snapshot.replace_once('one two', 'missing', 'three')
        with self.assertRaises(RuntimeError):
            snapshot.replace_once('one one', 'one', 'three')

    def test_snapshot_rejects_stale_reply_and_clock(self):
        channel = Mock()
        with patch.object(snapshot.time, 'time', return_value=10):
            channel.recv.return_value = bytes(32)
            with self.assertRaises(RuntimeError):
                snapshot.check_live(channel)
            channel.recv.side_effect = lambda *_: channel.sendall.call_args.args[0] + struct.pack('>d', 7)
            with self.assertRaises(RuntimeError):
                snapshot.check_live(channel)
            channel.recv.side_effect = lambda *_: channel.sendall.call_args.args[0] + struct.pack('>d', 10)
            snapshot.check_live(channel)

    def test_snapshot_uses_fresh_guest_checks_before_reply(self):
        channel = Mock()
        data = struct.pack('>d', 10) + bytes(16)
        channel.read.side_effect = [data[:3], data[3:]]
        channel.write.return_value = 32
        with patch.object(cold_boot.time, 'time', return_value=10), patch.object(cold_boot, 'verify_restart') as verify:
            cold_boot.answer_challenge(channel, ['images'])
            verify.assert_called_once_with(['images'])
            channel.write.assert_called_once_with(data + struct.pack('>d', 10))
            channel.reset_mock()
            channel.read.side_effect = [data]
            verify.side_effect = ValueError
            with self.assertRaises(ValueError):
                cold_boot.answer_challenge(channel, [])
            channel.write.assert_not_called()

    def test_guest_rejects_invalid_snapshot_clock(self):
        channel = Mock()
        for value in (float('nan'), 0, 320):
            channel.read.return_value = struct.pack('>d', value) + bytes(16)
            with patch.object(cold_boot.time, 'time', return_value=10), patch.object(cold_boot, 'verify_restart') as verify:
                with self.assertRaises(ValueError):
                    cold_boot.answer_challenge(channel, [])
                verify.assert_not_called()
                channel.write.assert_not_called()

    def test_only_exclusive_snapshot_files_may_be_used(self):
        supervisor = Mock()
        proc = Mock()
        proc.wait.return_value = 0
        disk = self.root / 'paused.vz'
        disk.write_bytes(b'stale')
        with self.assertRaises(FileExistsError):
            snapshot.save(self.root, supervisor, proc)
        supervisor.sendall.assert_not_called()
        disk.unlink()
        def receipt(*args):
            disk.write_bytes(b'invalid')
            disk.chmod(0o644)
            return b'K' + supervisor.sendall.call_args.args[0][1:]
        supervisor.recv.side_effect = receipt
        with self.assertRaises(RuntimeError):
            snapshot.save(self.root, supervisor, proc)

    def test_default_run_uses_all_verified_packs_and_resident_resume(self):
        flags = macos.default_run(self.root)
        self.assertEqual(flags[:2], [str(self.root / 'base.spz'), str(self.root / 'service.raw')])
        self.assertEqual(flags[flags.index('--worker') + 1], str(self.root / 'worker.raw'))
        self.assertEqual(flags[flags.index('--sha256') + 1], macos.BASE)
        self.assertIn('--stream', flags)
        self.assertEqual(flags[flags.index('--resident') + 1], '1')
        self.assertNotIn('--lazy', flags)

    def test_resident_checks_challenge_every_resume_and_advance_sequence(self):
        supervisor = Mock()
        verify = Mock()
        supervisor.recv.side_effect = lambda *_: b'K' + supervisor.sendall.call_args.args[0][1:]
        with patch.object(macos.time, 'sleep'), patch.object(snapshot, 'check_live') as live, patch('builtins.print'):
            self.assertEqual(macos.resident_checks(supervisor, verify, 2, 5), 5)
            self.assertEqual(live.call_count, 2)
            self.assertEqual([row.args[0] for row in supervisor.sendall.call_args_list],
                             [op + struct.pack('<Q', idx) for idx, op in enumerate([b'P', b'R', b'P', b'R'], 1)])
            live.side_effect = RuntimeError('stale response')
            with self.assertRaises(RuntimeError):
                macos.resident_checks(supervisor, verify, 1, 5)
            supervisor.recv.side_effect = [b'K' + struct.pack('<Q', 1), b'K' + struct.pack('<Q', 1)]
            with self.assertRaises(RuntimeError):
                macos.resident_checks(supervisor, verify, 1, 5)
            self.assertEqual(live.call_count, 3)

    def test_assembly_requires_disposable_mount(self):
        script = Path(__file__).with_name('assemble.sh')
        result = subprocess.run(['sh', script, self.root, self.archive, self.disk], check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(self.root.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
