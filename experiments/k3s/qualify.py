"""Time an offline Orka task in a fresh Apple silicon k3s lab guest."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import tempfile
import time
from types import SimpleNamespace
import uuid

import macos
import snapshot
import sparse

HERE = Path(__file__).resolve().parent
TARGET = '/opt/bridge/guest/'


def instrument(root, debugfs):
    def edit(request):
        return subprocess.run([debugfs, '-w', '-R', request, 'os.raw'], check=True, capture_output=True, cwd=root)

    script = (HERE / 'cold_boot.py').read_text()
    edit('dump ' + TARGET + 'lifecycle.py original.py')
    if (root / 'original.py').read_text() != script:
        raise ValueError('unexpected lifecycle source')
    hook = '                    answer_challenge(channel, rows)'
    if script.count(hook) != 1:
        raise ValueError('unexpected lab protocol')
    script = script.replace(hook, hook + """
                    if not (DATA / 'task-once').exists():
                        (DATA / 'task-once').touch(exist_ok=False)
                        import task_probe
                        task_probe.report(channel, ENV, rows)""")
    (root / 'lifecycle.py').write_text(script)
    (root / 'task_probe.py').write_bytes((HERE / 'task_probe.py').read_bytes())
    edit('rm ' + TARGET + 'lifecycle.py')
    for file in ('lifecycle.py', 'task_probe.py'):
        edit('write ' + file + ' ' + TARGET + file)
        edit('dump ' + TARGET + file + ' copy-' + file)
        if (root / file).read_bytes() != (root / ('copy-' + file)).read_bytes():
            raise ValueError('instrumentation verification failed')


def build(files, debugfs, dest):
    with tempfile.TemporaryDirectory(prefix='bridge-proof-') as folder:
        root = Path(folder).resolve()
        raw = root / 'os.raw'
        sparse.restore(files / 'base.spz', raw, macos.BASE)
        instrument(root, debugfs.resolve())
        digest = sparse.pack(raw, dest)
        sparse.restore(dest, root / 'recheck.raw', digest)
        if not same_contents(raw, root / 'recheck.raw'):
            raise ValueError('restored test disk does not match')
        print(digest, dest.stat().st_size)


def same_contents(left, right):
    with left.open('rb') as a, right.open('rb') as b:
        while block := a.read(1 << 20):
            if b.read(len(block)) != block:
                return False
        return not b.read(1)


def receive(channel, record, start):
    channel.settimeout(160)
    sent = time.monotonic()
    channel.sendall(b'T')
    result = channel.recv(1)
    if result == b'S':
        observed = time.monotonic()
        record['first_s'] = round(observed - start, 3)
        record['task_s'] = round(observed - sent, 3)
    elif result != b'E':
        raise ValueError('missing Task result')
    length, = struct.unpack('>I', channel.recv(4, socket.MSG_WAITALL))
    if length < 1 or length >= 8192:
        raise ValueError('bad receipt size')
    payload = channel.recv(length, socket.MSG_WAITALL)
    if len(payload) != length:
        raise ValueError('incomplete receipt')
    return json.loads(payload)


def trial(root, exe, files, proof, sha256, rate):
    source = proof or files / 'base.spz'
    digest = sha256 if proof else macos.BASE
    record = dict(case='proof' if proof else 'baseline', mbps=rate, base_sha256=digest)
    with ThreadPoolExecutor(max_workers=1) as pool:
        start = time.monotonic()
        if rate:
            source = macos.artifact(source, root, 'base.spz', rate, digest)
        args = SimpleNamespace(base=source, service=files / 'service.raw', worker=files / 'worker.raw',
                               lazy=None, rate_mbps=rate)
        pipeline = macos.Pipeline(root, args, pool, start)
        pipeline.begin('full')
        macos.restore(source, root / 'os.raw', digest)
        macos.extract_boot(root / 'os.raw', root)
        config = macos.setup(exe, root, 2)

        def hold(supervisor, channel):
            record['ready_s'] = round(time.monotonic() - start, 3)
            record['bytes'] = pipeline.total
            if proof:
                record['receipt'] = receive(channel, record, start)
                record['proof_s'] = round(time.monotonic() - start, 3)
                channel.settimeout(40)
                snapshot.check_live(channel)
                record['healthy_after'] = True
            return 1

        macos.session(exe, root, str(uuid.uuid4()), config, True, {}, False, pipeline, hold=hold)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('files', type=Path)
    parser.add_argument('--debugfs', type=Path)
    parser.add_argument('--build', type=Path)
    parser.add_argument('--proof', type=Path)
    parser.add_argument('--sha256')
    parser.add_argument('--helper', type=Path)
    parser.add_argument('--rate-mbps', type=int, choices=[100])
    options = parser.parse_args()
    os.umask(0o077)
    if options.build or options.debugfs:
        if not (options.build and options.debugfs) or options.proof or options.sha256:
            parser.error('supply --build and --debugfs together for a test image')
        return build(options.files, options.debugfs, options.build)
    if bool(options.proof) != bool(options.sha256):
        parser.error('a separate trusted digest is required with --proof')
    with tempfile.TemporaryDirectory(prefix='bridge-task-') as directory:
        root = Path(directory).resolve()
        exe = options.helper.resolve() if options.helper else macos.helper(root, streaming=True, resident=True)
        record = trial(root, exe, options.files.resolve(), options.proof, options.sha256, options.rate_mbps)
        print(json.dumps(record), flush=True)
        if 'error' in record.get('receipt', {}):
            raise SystemExit(1)


if __name__ == '__main__':
    main()
