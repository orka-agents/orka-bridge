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

from prepare import checked
from sparse import restore

REPO = Path(__file__).resolve().parents[2]
SERVICE = '30dfbe73aad2fcd694fa882cdcb3c4a7f6de4a9fb90b4db5ee3394a5ac49acb3'
WORKER = '55dfb5f3190a906b756b4587b8e6b02e194112b154bfeb92e21bda92a9850ab5'


def helper(tmp):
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
    subprocess.run(['bash', tmp / script], check=True)
    return tmp / 'app/src-tauri/gen/apple-helper/BridgeVM'


def require(condition):
    if not condition:
        raise RuntimeError('lab VM protocol error')


def session(exe, root):
    ident = str(uuid.uuid4())
    with (root / 'state.raw').open('xb') as disk:
        disk.truncate(32 << 30)
    config = dict(version=1, memoryBytes=6 << 30, installationPath=str(root),
                  osDiskPath=str(root / 'os.raw'), stateDiskPath=str(root / 'state.raw'),
                  machineId=list(subprocess.check_output([exe, '--machine-identifier'])),
                  mac=[2, *os.urandom(5)], createEFI=True)
    (root / 'config').write_text(json.dumps(config))
    supervisor, child_s = socket.socketpair()
    guest, child_g = socket.socketpair()
    with supervisor, guest, guest.makefile('rb') as reader:
        supervisor.settimeout(120)
        guest.settimeout(120)
        with child_s, child_g, (root / 'config').open('rb') as cfg, (root / 'owner').open('xb+') as owner:
            channels = dict(config=cfg, supervisor=child_s, guest=child_g, ownership=owner)
            flags = [x for name, f in channels.items() for x in ('--' + name + '-fd', str(f.fileno()))]
            started = time.monotonic()
            proc = subprocess.Popen([exe, *flags], pass_fds=[f.fileno() for f in channels.values()],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        boot = dict(installationId=ident, generation=1, bootNonce=str(uuid.uuid4()), stateCreation='new',
                    stateFsUuid=ident, stateBytes=32 << 30, hostUtc=int(time.time()))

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
            for i, stage in enumerate(('early', 'serve'), 1):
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
    args = parser.parse_args()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix='bridge-k3s-') as folder:
        root = Path(folder).resolve()
        exe = helper(root)
        with (root / 'stage.raw').open('xb') as stage:
            for path, digest in ((args.service, SERVICE), (args.worker, WORKER)):
                if path:
                    with checked(path, digest).open('rb') as src:
                        shutil.copyfileobj(src, stage)
        started = time.monotonic()
        restore(args.base, root / 'os.raw', args.sha256)
        print('restore seconds', round(time.monotonic() - started, 3), flush=True)
        elapsed = session(exe, root)
        print('lab seconds', round(elapsed, 3), 'full' if args.worker else 'service-only')


if __name__ == '__main__':
    main()
