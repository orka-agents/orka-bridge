"""Prepare the persistent, reduced single-base Apple guest from the qualified slim profile."""
import argparse
import json
import os
from pathlib import Path
import shutil
import tempfile

import progressive_build as build
import sparse
from prepare import checked
from slim import encode

HERE = Path(__file__).resolve().parent
SLIM = '66e75eb5d2caca7153481c174e6a218452500586379b31cb411a9743ff0e7601'


def lifecycle(source):
    start = source.index('                while True:\n                    answer_challenge(')
    end = source.index('        except OSError as exc:', start)
    source = source[:start] + """                answer_challenge(channel, rows)
                import live_guest
                live_guest.serve(channel, ENV, rows, answer_challenge)
""" + source[end:]
    source = build.replace(source, """            verify_restart(rows)
            return""", """            verify_restart(rows)
            run('systemd-run', '--unit=bridge-lab-check', '--property=StandardOutput=null',
                '--property=StandardError=null', '/usr/bin/python3', str(Path(__file__).resolve()), 'check-lab')
            return""")
    compile(source, 'lifecycle.py', 'exec')
    return source


def update(disk):
    path = '/opt/bridge/guest/'
    script = lifecycle(disk.read(path + 'lifecycle.py').decode())
    disk.write(path + 'lifecycle.py', script.encode())
    disk.write(path + 'live_guest.py', (HERE / 'live_guest.py').read_bytes(), False)


def prepare(files, target, binary, pin):
    target.mkdir(mode=0o700)
    profile = json.loads(checked(files / 'progress.json', pin).read_bytes())
    if profile['parts']:
        raise ValueError('single base required')
    with tempfile.TemporaryDirectory() as root:
        disk = build.Disk(files / 'proof.spz', binary, Path(root), profile['base'])
        update(disk)
        profile['base'] = sparse.pack(disk.raw, target / 'proof.spz')
    for name in ('service.raw', 'worker.raw'):
        shutil.copyfile(files / name, target / name)
    (target / 'progress.json').write_bytes(encode(profile))
    print(build.sha(encode(profile)), sum(f.stat().st_size for f in target.iterdir()))


if __name__ == '__main__':
    args = argparse.ArgumentParser()
    args.add_argument('files', type=Path)
    args.add_argument('target', type=Path)
    args.add_argument('--debugfs', type=Path, required=True)
    args.add_argument('--pin', default=SLIM)
    os.umask(0o077)
    options = args.parse_args()
    prepare(options.files, options.target, options.debugfs, options.pin)
