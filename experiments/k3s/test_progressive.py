from compression import zstd
import hashlib
import io
from pathlib import Path
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
import uuid
from unittest.mock import Mock

import delivery
import guest_parts
import progress_run
import progressive as transfer
import progressive_build as build
import worker_profile


class Staging(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.args = SimpleNamespace(base=self.root / 'base', service=self.root / 'service',
                                    worker=self.root / 'worker', rate_mbps=None, lazy=None)
        self.args.base.touch()
        self.profile = {'archives': dict(delivery.ARCHIVES), 'parts': {}}
        sizes = [length for length, _ in delivery.ARCHIVES.values()]
        for path, size in [(self.args.service, sum(sizes[:2])), (self.args.worker, sum(sizes[2:]))]:
            with path.open('wb') as f:
                f.truncate(size)
        self.pool = Mock()

    def pipeline(self):
        return transfer.Progressive(self.root, self.args, self.pool, 0, self.profile)

    def test_no_parts_keeps_all_seven(self):
        host = self.pipeline()
        host.begin('full')
        self.assertEqual(len(host.jobs), 7)
        self.assertEqual(host.size + 512, host.stage.stat().st_size)

    def test_progressive_order_and_alignment(self):
        start = self.pipeline().size
        for name, (size, sha) in transfer.PARTS.items():
            (self.root / name).write_bytes(b'x')
            self.profile['parts'][name] = dict(length=1, offset=start, bytes=size, sha256=sha)
            start += transfer.aligned(size)
        host = self.pipeline()
        host.begin('full')
        self.assertEqual(len(host.jobs), 9)
        self.assertEqual([call.args[1] for call in self.pool.submit.call_args_list[:2]], ['k3s.zst', 'dns.tar'])
        self.assertEqual(host.stage.stat().st_size, start + 512)
        self.profile['parts']['dns.tar']['offset'] -= 512
        with self.assertRaises(ValueError):
            self.pipeline().begin('full')

    def test_bad_pins_and_sizes(self):
        self.profile['archives']['controller'] = (29624320, '0' * 64)
        with self.assertRaises(ValueError):
            self.pipeline()
        self.profile['archives'] = dict(delivery.ARCHIVES)
        self.profile['archives']['ai-worker'] = (33, 'a' * 64)
        with self.assertRaises(ValueError):
            self.pipeline()
        self.profile['archives'] = dict(delivery.ARCHIVES)
        self.args.worker.write_bytes(b'x')
        with self.assertRaises(ValueError):
            self.pipeline()

    def test_refuse_incomplete_profiles(self):
        self.profile['parts'] = {'dns.tar': {}}
        with self.assertRaises(ValueError):
            self.pipeline().begin('full')
        self.profile['parts'] = {}
        with self.assertRaises(ValueError):
            self.pipeline().begin('service')
        del self.profile['archives']['ai-worker']
        with self.assertRaises(ValueError):
            self.pipeline()

    def test_bounded_single_frame(self):
        raw = b'A' * 8192
        data = zstd.compress(raw)
        row = dict(length=len(data), bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        self.assertEqual(transfer.decode(data, row, True), raw)
        for blob, options in [(data, dict(bytes=2)), (data, dict(sha256='0' * 64)),
                              (data + data, dict(length=len(data) * 2)), (data[:-1], dict(length=len(data) - 1))]:
            with self.assertRaises(ValueError):
                transfer.decode(blob, {**row, **options}, True)

    def test_no_ack_no_write(self):
        target = self.root / 'k3s'
        with self.assertRaises(ConnectionError):
            guest_parts.receive_part(io.BytesIO(), {}, target, True)
        self.assertFalse(target.exists())


class Runtime(unittest.TestCase):
    def test_task_receipt(self):
        item = dict(task=str(uuid.uuid4()), job=str(uuid.uuid4()), pod=str(uuid.uuid4()),
                    task_owner_verified=True, job_owner_verified=True, phase='Succeeded',
                    worker=dict(image='sha256:' + 'a' * 64, exit=0))
        record = dict(first_s=20, healthy_after=True, receipt=dict(checks=[item]))
        self.assertTrue(progress_run.passed(record))
        for bad in (dict(checks=[]), dict(checks=[item], error='failure'), dict(checks=[item, item])):
            self.assertFalse(progress_run.passed(dict(record, receipt=bad)))
        for invalid in (dict(pod=item['job']), dict(phase='Failed'), dict(worker=dict(exit=1)),
                        dict(job_owner_verified=False), dict(task_owner_verified=False)):
            self.assertFalse(progress_run.passed(dict(record, receipt=dict(checks=[dict(item, **invalid)]))))
        self.assertFalse(progress_run.passed(dict(record, healthy_after=False)))

    def test_pins_and_sources(self):
        with self.assertRaises(ValueError):
            worker_profile.derive(b'not the original')
        with self.assertRaises(ValueError):
            build.replace('twice twice', 'twice', '')
        source = build.checked(build.HERE / 'task_probe.py', build.PINS['task_probe.py']).read_text()
        probe = build.smoke_probe(source)
        self.assertIn(b"self.images['ai-worker']", probe)
        self.assertIn(b'get_ca_certs()', probe)
        self.assertIn(b'Intl.DateTimeFormat', probe)
        self.assertIn(b'require(container.get', probe)

    def test_layer_rejects_unknown_deletions_and_escapes(self):
        for name in ('../worker', '/worker', 'usr/.wh.worker'):
            layer = io.BytesIO()
            with tarfile.open(fileobj=layer, mode='w:') as archive:
                archive.addfile(tarfile.TarInfo(name))
            with self.assertRaises(ValueError):
                worker_profile.contents([layer.getvalue()])

    def test_reduced_commands(self):
        for path in ('worker', 'usr/bin/node', 'usr/bin/sh', 'usr/local/bin/python3', 'etc/ssl/certs/ca.pem'):
            self.assertTrue(worker_profile.selected(path))
        for path in ('usr/bin/apt', 'usr/bin/perl', 'usr/local/lib/python3.14/lib-dynload/_tkinter.so'):
            self.assertFalse(worker_profile.selected(path))
        with self.assertRaises(ValueError):
            worker_profile.runtime({})


if __name__ == '__main__':
    unittest.main()
