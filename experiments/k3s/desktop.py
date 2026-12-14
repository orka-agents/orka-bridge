"""Keep a verified local cluster available until its Bridge window closes."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import sys
import tempfile
import time
from types import SimpleNamespace
import uuid

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import macos
import snapshot


def report(event, elapsed=0):
    print('lab', event, round(elapsed * 1000), flush=True)


def hold(supervisor, verify, started):
    sequence = 1
    report('ready', time.monotonic() - started)
    for line in sys.stdin:
        if line == 'wake\n':
            macos.supervisor_call(supervisor, b'P', sequence)
            time.sleep(1)
            began = time.monotonic()
            macos.supervisor_call(supervisor, b'R', sequence + 1)
            sequence += 2
            snapshot.check_live(verify)
            report('woke', time.monotonic() - began)
        elif line == 'check\n':
            began = time.monotonic()
            snapshot.check_live(verify)
            report('checked', time.monotonic() - began)
        else:
            break
    return sequence


def main():
    os.umask(0o077)
    args = SimpleNamespace(base=HERE / 'base.spz', service=HERE / 'service.raw', worker=HERE / 'worker.raw',
                           lazy=None, rate_mbps=None)
    with tempfile.TemporaryDirectory(prefix='bridge-desktop-') as temp, ThreadPoolExecutor(max_workers=1) as pool:
        root = Path(temp).resolve()
        started = time.monotonic()
        report('restoring')
        pipeline = macos.Pipeline(root, args, pool, started)
        pipeline.begin('full')
        macos.restore(args.base, root / 'os.raw', macos.BASE)
        macos.extract_boot(root / 'os.raw', root)
        exe = HERE / 'BridgeLabVM'
        config = macos.setup(exe, root, 2)
        report('booting')
        macos.session(exe, root, str(uuid.uuid4()), config, True, {}, False, pipeline,
                      hold=lambda supervisor, verify: hold(supervisor, verify, started))


if __name__ == '__main__':
    main()
