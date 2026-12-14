"""Time a fresh disposable Bridge k3s guest on Apple silicon."""
import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import uuid

import snapshot
from prepare import checked
from sparse import restore

REPO = Path(__file__).resolve().parents[2]
SERVICE = '30dfbe73aad2fcd694fa882cdcb3c4a7f6de4a9fb90b4db5ee3394a5ac49acb3'
WORKER = '55dfb5f3190a906b756b4587b8e6b02e194112b154bfeb92e21bda92a9850ab5'


def helper(tmp, snapshots=False):
    native = Path('app/src-tauri/native/macos')
    script = Path('scripts/build-vm-helper-macos.sh')
    shutil.copytree(REPO / native, tmp / native)
    (tmp / 'scripts').mkdir()
    shutil.copy2(REPO / script, tmp / script)
    config = tmp / native / 'HelperConfiguration.swift'
    source = config.read_text()
    old = '(stateDiskPath, "bridge-state")].map'
    new = ('(stateDiskPath, "bridge-state"), '
           '(URL(fileURLWithPath: osDiskPath).deletingLastPathComponent().appendingPathComponent("stage.raw").path, '
           '"bridge-staging")].map')
    attachment = 'readOnly: false,'
    if source.count(old) != 1 or source.count(attachment) != 1:
        raise RuntimeError('review changed VM helper before using this experiment')
    config.write_text(source.replace(old, new).replace(attachment, 'readOnly: $0.1 == "bridge-staging",'))
    if snapshots:
        snapshot.enable(tmp / native)
    subprocess.run(['bash', tmp / script], check=True)
    return tmp / 'app/src-tauri/gen/apple-helper/BridgeVM'


def require(condition):
    if not condition:
        raise RuntimeError('lab VM protocol error')


def setup(exe, root, memory):
    with (root / 'state.raw').open('xb') as disk:
        disk.truncate(32 << 30)
    return dict(version=1, memoryBytes=memory << 30, installationPath=str(root),
                osDiskPath=str(root / 'os.raw'), stateDiskPath=str(root / 'state.raw'),
                machineId=list(subprocess.check_output([exe, '--machine-identifier'])),
                mac=[2, *os.urandom(5)])


def session(exe, root, ident, config, first, saved=None, save_next=False):
    resuming = saved is not None and not first
    (root / 'config').write_text(json.dumps(dict(config, createEFI=first)))
    supervisor, child_s = socket.socketpair()
    guest, child_g = socket.socketpair()
    verify, inlet = socket.socketpair()
    with supervisor, guest, verify, inlet, guest.makefile('rb') as reader:
        verify.settimeout(40)
        supervisor.settimeout(120)
        guest.settimeout(120)
        with child_s, child_g, (root / 'config').open('rb') as cfg, (root / 'owner').open('ab+') as owner:
            channels = dict(config=cfg, supervisor=child_s, guest=child_g, ownership=owner)
            flags = [x for name, f in channels.items() for x in ('--' + name + '-fd', str(f.fileno()))]
            io = inlet if saved is not None else subprocess.DEVNULL
            started = time.monotonic()
            proc = subprocess.Popen([exe, *flags], pass_fds=[f.fileno() for f in channels.values()],
                                    stdin=io, stdout=io, stderr=subprocess.DEVNULL, cwd=root,
                                    env={'LAB_RESTORE': '1' if resuming else '0'})
            inlet.close()
        boot = dict(installationId=ident, generation=1, bootNonce=str(uuid.uuid4()), stateCreation='new' if first else 'existing',
                    stateFsUuid=ident, stateBytes=32 << 30, hostUtc=int(time.time()))

        if resuming:
            boot['bootNonce'] = saved['bootNonce']
        elif saved is not None:
            saved['bootNonce'] = boot['bootNonce']

        def receive(kind):
            data = reader.readline(128 * 1024 + 1)
            require(data.endswith(b'\n') and len(data) <= 128 * 1024)
            msg = json.loads(data)
            require(msg['type'] == kind and msg['body']['version'] == 1)
            return msg['body']

        def send(i, op, payload=None):
            request = dict(version=1, requestId=i, bootNonce=boot['bootNonce'], body=dict(op=op, body=payload or {}))
            guest.sendall(json.dumps(dict(type='request', body=request)).encode() + b'\n')
            result = receive('result')
            require(result['requestId'] == i and result['bootNonce'] == boot['bootNonce'])
            return result['body']

        try:
            require(supervisor.recv(5, socket.MSG_WAITALL) == b'BRVM\x01')
            if resuming:
                (root / 'paused.vz').unlink()
                require(verify.recv(1) == b'V')
            stages = ((2, 'serve'),) if resuming else ((1, 'early'), (2, 'serve'))
            for i, stage in stages:
                hello = receive('hello')
                require(hello['stage'] == stage and hello.get('acceptedBootNonce') == (None if i == 1 else boot['bootNonce']))
                require(send(i, 'boot', boot if i == 1 else dict(boot, stateCreation='existing'))['op'] == 'ready')
            while time.monotonic() - started < 240:
                i += 1
                result = send(i, 'readiness')
                require(result['op'] == 'infrastructure' and result['body']['phase'] is None)
                state = result['body']['service']
                if state in ('failed', 'ready'):
                    break
                time.sleep(0.35)
            else:
                state = 'timeout'
            elapsed = time.monotonic() - started
            if state == 'ready' and saved is not None:
                if first:
                    require(verify.recv(1) == b'V')
                snapshot.check_live(verify)
                verified = time.monotonic() - started
                print('verified seconds', round(verified, 3), 'resume' if resuming else 'cold',
                      'guest service seconds', round(elapsed, 3), flush=True)
                if save_next:
                    snapshot.save(root, supervisor, proc)
                    return verified
                elapsed = verified
            supervisor.sendall(b'G' + struct.pack('<Q', 1))
            require(supervisor.recv(9, socket.MSG_WAITALL) == b'K' + struct.pack('<Q', 1))
            require(send(i + 1, 'shutdown')['op'] == 'ready')
            require(proc.wait(timeout=150) == 0)
            if state != 'ready':
                raise RuntimeError('lab service ' + state)
            return elapsed
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base', type=Path)
    parser.add_argument('service', type=Path)
    parser.add_argument('--worker', type=Path)
    parser.add_argument('--sha256', required=True)
    parser.add_argument('--prebind', action='store_true', help='use prebound local storage and faster probe checks')
    parser.add_argument('--restarts', type=int, choices=range(0, 11), default=0)
    parser.add_argument('--snapshots', type=int, choices=range(0, 11), default=0)
    parser.add_argument('--pause-seconds', type=int, default=5)
    parser.add_argument('--memory-gib', type=int, choices=range(2, 7), default=6)
    args = parser.parse_args()
    if args.prebind and not args.worker:
        parser.error('--prebind requires --worker')
    if args.restarts and not args.prebind:
        parser.error('--restarts requires --prebind')
    if args.snapshots and (not args.prebind or args.restarts):
        parser.error('--snapshots requires --prebind and cannot be combined with --restarts')
    if not 1 <= args.pause_seconds <= 180:
        parser.error('--pause-seconds must be between 1 and 180')
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix='bridge-k3s-') as folder:
        root = Path(folder).resolve()
        exe = helper(root, bool(args.snapshots))
        with (root / 'stage.raw').open('xb') as stage:
            for path, digest in ((args.service, SERVICE), (args.worker, WORKER)):
                if path:
                    with checked(path, digest).open('rb') as src:
                        shutil.copyfileobj(src, stage)
            if args.prebind:
                stage.write(b'bridge-lab-prebind-v1'.ljust(512, b'\0'))
        started = time.monotonic()
        restore(args.base, root / 'os.raw', args.sha256)
        print('restore seconds', round(time.monotonic() - started, 3), flush=True)
        config = setup(exe, root, args.memory_gib)
        ident = str(uuid.uuid4())
        mode = 'prebound' if args.prebind else 'full' if args.worker else 'service-only'
        saved = {} if args.snapshots else None
        for trial in range(args.restarts + args.snapshots + 1):
            if trial and args.snapshots:
                time.sleep(args.pause_seconds)
            elapsed = session(exe, root, ident, config, trial == 0, saved, trial < args.snapshots)
            if saved is None:
                print('lab seconds', round(elapsed, 3), mode, 'restart' if trial else 'cold', flush=True)


if __name__ == '__main__':
    main()
