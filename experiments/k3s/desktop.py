"""Keep a verified local cluster available until its Bridge window closes."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import select
import signal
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


def attempt(started, progress, connected):
    args = SimpleNamespace(base=HERE / 'base.spz', service=HERE / 'service.raw', worker=HERE / 'worker.raw',
                           lazy=None, rate_mbps=None)
    with tempfile.TemporaryDirectory(prefix='bridge-desktop-') as temp, ThreadPoolExecutor(max_workers=1) as pool:
        root = Path(temp).resolve()
        progress('restoring')
        pipeline = macos.Pipeline(root, args, pool, started)
        pipeline.begin('full')
        macos.restore(args.base, root / 'os.raw', macos.BASE)
        macos.extract_boot(root / 'os.raw', root)
        exe = HERE / 'BridgeLabVM'
        config = macos.setup(exe, root, 2)
        macos.session(exe, root, str(uuid.uuid4()), config, True, {}, False, pipeline,
                      hold=connected, progress=progress)


def expired(signum, frame):
    raise TimeoutError('cluster startup exceeded the deadline')


def run():
    started = time.monotonic()
    verified = False

    def connected(supervisor, verify):
        nonlocal verified
        signal.alarm(0)
        verified = True
        return hold(supervisor, verify, started)

    def progress(phase):
        if select.select([sys.stdin], [], [], 0)[0] and not sys.stdin.buffer.peek(1):
            raise EOFError
        if phase == 'booting':
            signal.alarm(75)
        report(phase)

    for retry in (False, True):
        try:
            attempt(started, progress, connected)
            return
        except EOFError:
            return
        except (TimeoutError, RuntimeError) as error:
            if verified:
                raise
            if retry:
                report('timeout' if isinstance(error, TimeoutError) else 'failed')
                raise
            report('retrying')
        finally:
            signal.alarm(0)


def main():
    os.umask(0o077)
    signal.signal(signal.SIGALRM, expired)
    run()


if __name__ == '__main__':
    main()
