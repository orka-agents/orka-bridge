"""Time a fresh disposable Bridge k3s guest on Apple silicon."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import uuid

import snapshot
from appliance import extract_boot
from delivery import Pipeline, artifact
from sparse import restore

REPO = Path(__file__).resolve().parents[2]
BASE = '86e81ebabfe4f4f22aca9aef4706fcc48fc769b4920220debc476d5bb2378fe0'
SERVICE = '104adc4ec98f836675b710644a74c48e566071d8d202a3257c10160fbb40f9f7'
WORKER = '79a276e2122b0a52fdc99e5b5c5ad48efc521d1f5dd2593a340a8401ca453282'

def helper(tmp, snapshots=False, streaming=False, resident=False):
    native = Path('app/src-tauri/native/macos')
    script = Path('scripts/build-vm-helper-macos.sh')
    shutil.copytree(REPO / native, tmp / native)
    (tmp / 'scripts').mkdir()
    shutil.copy2(REPO / script, tmp / script)
    config = tmp / native / 'HelperConfiguration.swift'
    source = config.read_text()
    start = '        let efi = URL(fileURLWithPath: installationPath)'
    end = '        let platform = VZGenericPlatformConfiguration()'
    if source.count(start) != 1 or source.count(end) != 1:
        raise RuntimeError('unexpected boot loader')
    source = source[:source.index(start)] + """        let directoryURL = URL(fileURLWithPath: installationPath)
        let loader = VZLinuxBootLoader(kernelURL: directoryURL.appendingPathComponent("kernel"))
        loader.initialRamdiskURL = directoryURL.appendingPathComponent("initrd")
        loader.commandLine = "root=/dev/vda rootfstype=ext4 rw console=hvc0 noresume systemd.unit=multi-user.target"
""" + source[source.index(end):]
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
    elif resident:
        snapshot.add_port(tmp / native, 'lab')
    elif streaming:
        snapshot.add_port(tmp / native, 'transfer')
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


def supervisor_call(channel, op, sequence):
    tag = struct.pack('<Q', sequence)
    channel.sendall(op + tag)
    require(channel.recv(9, socket.MSG_WAITALL) == b'K' + tag)


def resident_checks(supervisor, verify, count, delay):
    sequence = 1
    for _ in range(count):
        started = time.monotonic()
        supervisor_call(supervisor, b'P', sequence)
        paused = time.monotonic() - started
        time.sleep(delay)
        started = time.monotonic()
        supervisor_call(supervisor, b'R', sequence + 1)
        native = time.monotonic() - started
        snapshot.check_live(verify)
        print('resident verified seconds', round(time.monotonic() - started, 3),
              'native resume', round(native, 4), 'pause', round(paused, 4), flush=True)
        sequence += 2
    return sequence


def session(exe, root, ident, config, first, saved=None, save_next=False, pipeline=None, resident=0, delay=5, hold=None,
            progress=None, restart=False):
    resuming = saved is not None and not first and not restart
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
            io = inlet if saved is not None or pipeline else subprocess.DEVNULL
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
            if progress:
                progress('booting')
            require(supervisor.recv(5, socket.MSG_WAITALL) == b'BRVM\x01')
            if resuming:
                (root / 'paused.vz').unlink()
                require(verify.recv(1) == b'V')
            stages = ((2, 'serve'),) if resuming else ((1, 'early'), (2, 'serve'))
            for i, stage in stages:
                hello = receive('hello')
                require(hello['stage'] == stage and hello.get('acceptedBootNonce') == (None if i == 1 else boot['bootNonce']))
                require(send(i, 'boot', boot if i == 1 else dict(boot, stateCreation='existing'))['op'] == 'ready')
            if pipeline:
                if progress:
                    progress('images')
                pipeline.transfer(verify)
                verify.settimeout(40)
            if progress:
                progress('services')
            while time.monotonic() - started < 1200:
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
            if progress and state == 'ready':
                progress('verifying')
            if state == 'ready' and saved is not None:
                if not resuming:
                    require(verify.recv(1) == b'V')
                snapshot.check_live(verify)
                verified = time.monotonic() - started
                print('verified seconds', round(verified, 3), 'resume' if resuming else 'cold',
                      'guest service seconds', round(elapsed, 3), flush=True)
                if save_next:
                    snapshot.save(root, supervisor, proc)
                    return verified
                elapsed = verified
            sequence = resident_checks(supervisor, verify, resident, delay) if state == 'ready' else 1
            if state == 'ready' and hold:
                sequence = hold(supervisor, verify)
            supervisor_call(supervisor, b'G', sequence)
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


def default_run(root):
    return [str(root / 'base.spz'), str(root / 'service.raw'), '--worker', str(root / 'worker.raw'),
            '--sha256', BASE, '--stream', '--resident', '1']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base', type=Path)
    parser.add_argument('service', type=Path)
    parser.add_argument('--worker', type=Path)
    parser.add_argument('--sha256', required=True)
    parser.add_argument('--stream', action='store_true', help='boot during pack transfer')
    parser.add_argument('--lazy', choices=('ai', 'general'), help='request one worker path after service readiness')
    parser.add_argument('--rate-mbps', type=int, help='replay a private HTTP transfer at the selected rate')
    parser.add_argument('--restarts', type=int, choices=range(0, 11), default=0)
    parser.add_argument('--resident', type=int, choices=range(0, 11), default=0)
    parser.add_argument('--snapshots', type=int, choices=range(0, 11), default=0)
    parser.add_argument('--pause-seconds', type=int, default=5)
    parser.add_argument('--memory-gib', type=int, choices=range(2, 7), default=2)
    args = parser.parse_args(sys.argv[1:] or default_run(REPO))
    if args.lazy and (not args.stream or not args.worker):
        parser.error('--lazy requires --stream and --worker')
    if args.rate_mbps is not None and not 5 <= args.rate_mbps <= 10000:
        parser.error('--rate-mbps must be between 5 and 10000')
    if (args.snapshots or args.restarts) and (args.stream or not args.worker):
        parser.error('disk restore and restart require a complete local stage disk')
    if args.resident and (args.lazy or not args.worker):
        parser.error('resident checks require a complete cluster')
    if sum(bool(n) for n in (args.resident, args.snapshots, args.restarts)) > 1:
        parser.error('choose one of --snapshots, --resident or --restarts')
    if not 1 <= args.pause_seconds <= 180:
        parser.error('--pause-seconds must be between 1 and 180')
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix='bridge-k3s-') as folder, ThreadPoolExecutor(max_workers=1) as pool:
        root = Path(folder).resolve()
        exe = helper(root, bool(args.snapshots), args.stream, args.resident)
        mode = args.lazy or ('full' if args.worker else 'service')
        started = time.monotonic()
        base = args.base
        if args.rate_mbps:
            base = artifact(base, root, 'base.spz', args.rate_mbps, args.sha256)
        total = base.stat().st_size
        pipeline = Pipeline(root, args, pool, started) if args.stream else None
        if pipeline:
            pipeline.begin(mode)
        else:
            with (root / 'stage.raw').open('xb') as stage:
                for path, digest, name in [(args.service, SERVICE, 'service.raw'), (args.worker, WORKER, 'worker.raw')]:
                    if path:
                        pack = artifact(path, root, name, args.rate_mbps, digest)
                        with pack.open('rb') as src:
                            shutil.copyfileobj(src, stage)
                        total += pack.stat().st_size
                stage.write(b'bridge-lab-prebind-v1'.ljust(512, b'\0'))
        restoring = time.monotonic()
        restore(base, root / 'os.raw', args.sha256)
        extract_boot(root / 'os.raw', root)
        print('restore seconds', round(time.monotonic() - restoring, 3), flush=True)
        config = setup(exe, root, args.memory_gib)
        ident = str(uuid.uuid4())
        saved = {} if args.snapshots or args.resident else None
        for trial in range(args.restarts + args.snapshots + 1):
            if trial and args.snapshots:
                time.sleep(args.pause_seconds)
            overhead = time.monotonic() - started
            elapsed = session(exe, root, ident, config, trial == 0, saved, trial < args.snapshots,
                              pipeline, args.resident, args.pause_seconds)
            if saved is None:
                print('lab seconds', round(elapsed, 3), mode, 'restart' if trial else 'cold', flush=True)
            if not trial:
                print('total cold seconds', round(overhead + elapsed, 3), 'bytes', pipeline.total if pipeline else total,
                      'Mbps', args.rate_mbps or 'local', flush=True)


if __name__ == '__main__':
    main()
