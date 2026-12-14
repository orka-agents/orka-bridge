"""Run a task on a verified, disposable staged Bridge image."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import uuid

import macos
from progressive import Progressive
from prepare import checked
from qualify import receive
import snapshot


def run(root, exe, files, profile, rate):
    source = files / 'proof.spz'
    digest = profile['base']
    record = dict(case='staged' if profile['parts'] else 'monolithic', mbps=rate, base_sha256=digest)
    with ThreadPoolExecutor(max_workers=1) as pool:
        start = time.monotonic()
        if rate:
            source = macos.artifact(source, root, 'base.spz', rate, digest)
        record['base_s'] = round(time.monotonic() - start, 3)
        args = SimpleNamespace(base=source, service=files / 'service.raw', worker=files / 'worker.raw',
                               lazy=None, rate_mbps=rate)
        pipeline = Progressive(root, args, pool, start, profile)
        pipeline.inputs = files
        pipeline.begin('full')
        macos.restore(source, root / 'os.raw', digest)
        macos.extract_boot(root / 'os.raw', root)
        config = macos.setup(exe, root, 2)

        def hold(supervisor, channel):
            record['ready_s'] = round(time.monotonic() - start, 3)
            record['bytes'] = pipeline.total
            record['parts'] = pipeline.clock
            record['receipt'] = receive(channel, record, start)
            record['proof_s'] = round(time.monotonic() - start, 3)
            channel.settimeout(40)
            snapshot.check_live(channel)
            record['healthy_after'] = True
            return 1

        record['helper_s'] = round(time.monotonic() - start, 3)
        macos.session(exe, root, str(uuid.uuid4()), config, True, {}, False, pipeline, hold=hold)
    return record


def passed(record):
    receipt = record['receipt']
    checks = receipt.get('checks', [])
    if 'error' in receipt or 'first_s' not in record or len(checks) != 1 or not record.get('healthy_after'):
        return False
    return verified_item(checks[0])


def verified_item(item):
    try:
        uids = {uuid.UUID(item[key]) for key in ('task', 'job', 'pod')}
        return (len(uids) == 3 and item['task_owner_verified'] is True and item['job_owner_verified'] is True
                and item['phase'] == 'Succeeded' and item['worker']['exit'] == 0
                and re.fullmatch('sha256:[0-9a-f]{64}', item['worker']['image']) is not None)
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('files', type=Path)
    parser.add_argument('--sha256', required=True)
    parser.add_argument('--helper', type=Path)
    parser.add_argument('--rate-mbps', type=int, choices=[100])
    options = parser.parse_args()
    os.umask(0o077)
    profile = json.loads(checked(options.files / 'progress.json', options.sha256).read_bytes())
    with tempfile.TemporaryDirectory(prefix='bridge-progress-') as directory:
        root = Path(directory).resolve()
        exe = options.helper.resolve() if options.helper else macos.helper(root, streaming=True, resident=True)
        record = run(root, exe, options.files.resolve(), profile, options.rate_mbps)
        print(json.dumps(record), flush=True)
        if not passed(record):
            raise SystemExit(1)


if __name__ == '__main__':
    main()
