"""Prepare separate local lab payloads, retaining the verified Task probe."""
import argparse
from compression import zstd
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import macos
from prepare import checked
from progressive import PARTS, aligned
from slim import encode
import sparse
import worker_profile

HERE = Path(__file__).resolve().parent
PROOF = 'e36264555e8a98ece396e39747854de50bd9045965b3fcde327fb18ac125e06b'
PINS = {
    'task_probe.py': 'd1155f89f77af6f9a13dde6b708ce0beb8d1bdfa9ae99e74ad561528970a845b',
    'images.json': '296ee9fc161e5b40697f008d9715e503aba7917c14890083903774094db72b6e',
    'install.json': 'fa87f4dfd3a7609e8f7d205216968d7227d192541b5fcb3b27d0738ec832b370',
    'lifecycle.py': '9ced3bbfdc9520dd5f85a422e9dd09b7477346a81d83f11f26b498666b43dae0',
    'k3s': PARTS['k3s.zst'][1],
    'dns.tar': PARTS['dns.tar'][1],
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def replace(text, old, new):
    if text.count(old) != 1:
        raise ValueError('expected exactly one match')
    return text.replace(old, new)


def stream_lifecycle(source, parts):
    size = sum(aligned(part['bytes']) for part in parts.values())
    source = replace(source, 'stage_mode(disk, service_bytes, total_bytes)\n', f'stage_mode(disk, service_bytes, total_bytes + {size})\n')
    source = replace(source, "    mark('begin')", """    mark('begin')
    from guest_parts import receive_part
    parts = json.loads((ROOT / 'parts.json').read_bytes())
    if mode != 'full' or not streaming or restarting or not LAB_PORT.is_char_device():
        raise ValueError('requires new staged lab')
    link = LAB_PORT.open('r+b', buffering=0)
    receive_part(link, parts['k3s.zst'], Path(K3S), binary=True)
    mark('k3s-staged')
    receive_part(link, parts['dns.tar'], ROOT / 'dns.tar')
    mark('dns-staged')""")
    return replace(source, "transfer.open('r+b', buffering=0) if streaming else nullcontext()", 'link')


class Disk:
    def __init__(self, src, binary, root, pin=PROOF):
        self.debugfs = binary.resolve()
        self.root = root
        self.raw = root / 'os.raw'
        sparse.restore(src, self.raw, pin)

    def edit(self, request):
        return subprocess.run([self.debugfs, '-w', '-R', request, 'os.raw'], check=True,
                              capture_output=True, cwd=self.root).stdout

    def read(self, target):
        name = target.rsplit('/', 1)[-1]
        self.edit('dump ' + target + ' ' + name)
        return checked(self.root / name, PINS[name]).read_bytes()

    def write(self, target, data, overwrite=True):
        if overwrite:
            self.edit('rm ' + target)
        with tempfile.TemporaryDirectory(dir=self.root) as td:
            prefix = Path(td).name
            (Path(td) / 'in').write_bytes(data)
            self.edit(f'write {prefix}/in {target}')
            self.edit(f'dump {target} {prefix}/out')
            if (Path(td) / 'out').read_bytes() != data:
                raise ValueError('guest file verification failed')

    def discard(self, target):
        if target not in ('/opt/bridge/k3s-lab/k3s', '/opt/bridge/k3s-lab/dns.tar'):
            raise ValueError('unknown removable payload')
        blocks = [int(i) for i in self.edit('blocks ' + target).split()]
        if not blocks or any(b < 1 or b >= (sparse.SIZE - (64 << 20)) // 4096 for b in blocks):
            raise ValueError('invalid guest extent')
        with self.raw.open('r+b') as handle:
            for block in blocks:
                handle.seek(4096 * block)
                handle.write(bytes(4096))
        self.edit('rm ' + target)


def volatile_cache(source):
    return replace(source, "    options = [", """    if restarting:
        raise ValueError('fresh disposable lab required')
    cache = DATA / 'agent/containerd'
    cache.mkdir(parents=True, exist_ok=True)
    run('mount', '-t', 'tmpfs', '-o', 'size=850M,mode=0700', 'tmpfs', str(cache))
    options = [""")


def smoke_probe(source):
    script = (
        'test -x /worker || exit 41; mkdir -p /tmp/orka-exec || exit 42; test -w /tmp/orka-exec || exit 43; '
        'python3 -c "import ssl,hashlib,sqlite3,ctypes,math; assert sum(range(101)) == 5050; '
        'assert ssl.create_default_context().get_ca_certs()"; '
        'node -e "if (Array.from({length:100},(_,i)=>i+1).reduce((s,i)=>s+i,0)!==5050 || '
        '!Intl.DateTimeFormat.supportedLocalesOf([String.fromCharCode(102,114)]).length) process.exit(1)"'
    )
    source = replace(source, "ref = self.images['session-loader']", "ref = self.images['ai-worker']")
    source = replace(source, "        return self.submit(NAME, spec, 'session-loader')",
                     f"        spec['command'] = ['/bin/sh', '-ec', {script!r}]\n"
                     "        return self.submit(NAME, spec, 'ai-worker')")
    compile(source, 'task_probe.py', 'exec')
    return source.encode()


def build(files, dest, binary, profile, smoke):
    streaming = profile in ('stream', 'stream-cache')
    cache = profile in ('cache', 'stream-cache')
    dest.mkdir(exist_ok=False, mode=0o700)
    with tempfile.TemporaryDirectory() as temp:
        disk = Disk(files / 'proof.spz', binary, Path(temp))
        lab = '/opt/bridge/k3s-lab/'
        lifecycle = '/opt/bridge/guest/lifecycle.py'
        source = disk.read(lifecycle).decode()
        rows = json.loads(disk.read(lab + 'images.json'))
        plan = disk.read(lab + 'install.json').decode()
        shutil.copyfile(checked(files / 'service.raw', macos.SERVICE), dest / 'service.raw')
        payload = checked(files / 'worker.raw', macos.WORKER).read_bytes()
        if profile != 'original':
            row = rows[2]
            length = row['bytes']
            raw, ref, config = worker_profile.derive(payload[:length])
            plan = replace(plan, row['reference'], ref)
            row.update(reference=ref, config=config, sha256=sha(raw), bytes=len(raw))
            for item in rows[3:]:
                item['offset'] += len(raw) - length
            disk.write(lab + 'install.json', plan.encode())
            disk.write(lab + 'images.json', encode(rows))
            payload = raw + payload[length:]
        (dest / 'worker.raw').write_bytes(payload)
        parts = {}
        if streaming:
            offset = sum(r['bytes'] for r in rows)
            for name, filename in [('k3s.zst', 'k3s'), ('dns.tar', 'dns.tar')]:
                media = disk.read(lab + filename)
                disk.discard(lab + filename)
                data = zstd.compress(media, level=16) if filename == 'k3s' else media
                parts[name] = dict(offset=offset, length=len(data), digest=sha(data), bytes=len(media), sha256=sha(media))
                (dest / name).write_bytes(data)
                offset += aligned(len(media))
            disk.write(lab + 'parts.json', encode(parts), False)
            disk.write('/opt/bridge/guest/guest_parts.py', (HERE / 'guest_parts.py').read_bytes(), False)
            source = stream_lifecycle(source, parts)
        if cache:
            source = volatile_cache(source)
        if smoke:
            path = '/opt/bridge/guest/task_probe.py'
            disk.write(path, smoke_probe(disk.read(path).decode()))
        compile(source, 'lifecycle.py', 'exec')
        disk.write(lifecycle, source.encode())
        pin = sparse.pack(disk.raw, dest / 'proof.spz')
        manifest = dict(base=pin, parts=parts, archives={r['name']: [r['bytes'], r['sha256']] for r in rows})
        (dest / 'progress.json').write_bytes(encode(manifest))
        print('profile', sha(encode(manifest)), 'base', (dest / 'proof.spz').stat().st_size,
              'payload', sum(p.stat().st_size for p in dest.iterdir() if p.name != 'progress.json'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('files', type=Path)
    parser.add_argument('dest', type=Path)
    parser.add_argument('--debugfs', required=True, type=Path)
    parser.add_argument('--profile', choices=('original', 'slim', 'stream', 'cache', 'stream-cache'), default='cache')
    parser.add_argument('--worker-smoke', action='store_true', help='Build a separate AI image smoke-test guest')
    args = parser.parse_args()
    os.umask(0o077)
    build(args.files, args.dest, args.debugfs, args.profile, args.worker_smoke)
