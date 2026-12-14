"""Build images for the pinned local profile and compile a secret-free install plan."""
import argparse
from compression import zstd
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import posixpath
import struct
import sys
import subprocess
import tarfile
import tempfile

from prepare import add, checked
from slim import digest, encode, put_blob, read_blob
import cold_boot

SOURCE = {
    'images.json': '77acaea1969f75d6851dec3d8bcc5dbb9b0848dd9da8d9c88f1f5d81719f2f96',
    'values.json': '5e4521151d43bb8418a8e6a6daf2a907b1256d506443fe494c6f5e22302dcba4',
    'service.raw': '38f7802da725daac8676d0896d459c764ec34eb8a1b8e3780d49812113239066',
    'worker.raw': '79a276e2122b0a52fdc99e5b5c5ad48efc521d1f5dd2593a340a8401ca453282',
}
CHART = '11cc020b923dd5bc810a6f3b97f236a6e3123ce8ad80791d912c0af760abcca8'


def dependencies(data):
    if data[:6] != b'\x7fELF\x02\x01' or data[18:20] != b'\xb7\x00':
        raise ValueError('expected an ARM64 Linux executable')
    off, = struct.unpack_from('<Q', data, 40)
    size, count = struct.unpack_from('<HH', data, 58)
    sections = [struct.unpack_from('<IIQQQQIIQQ', data, off + i * size) for i in range(count)]
    for section in sections:
        if section[1] != 6:
            continue
        strings = sections[section[6]]
        for idx in range(section[4], section[4] + section[5], section[9]):
            kind, offset = struct.unpack_from('<qQ', data, idx)
            if kind == 1:
                yield data[strings[4]+offset:].split(b'\0', 1)[0].decode('ascii')


def uncompressed(blob, diff):
    raw = zstd.decompress(blob) if blob.startswith(b'\x28\xb5\x2f\xfd') else gzip.decompress(blob)
    if digest(raw) != diff:
        raise ValueError('invalid layer content')
    return raw


def git_root(layers):
    entries = {}
    for blob, diff in layers:
        with tarfile.open(fileobj=io.BytesIO(uncompressed(blob, diff)), mode='r:') as layer:
            for member in layer:
                key = posixpath.normpath(member.name)
                if key.startswith(('/', '../')) or '/.wh.' in key:
                    raise ValueError('unexpected pinned layer layout')
                entries[key] = (member, layer.extractfile(member).read() if member.isfile() else None)
    chosen = set()

    def include(key):
        if key in chosen or key in ('.', ''):
            return
        member, data = entries[key]
        chosen.add(key)
        parent = posixpath.dirname(key)
        if parent in entries:
            include(parent)
        if member.issym() or member.islnk():
            base = parent if member.issym() else ''
            include(posixpath.normpath(posixpath.join(base, member.linkname)).lstrip('/'))
        if data and data.startswith(b'\x7fELF'):
            for lib in dependencies(data):
                include('usr/lib/aarch64-linux-gnu/' + lib)

    for key in ('bin', 'lib', 'etc/passwd', 'etc/group', 'etc/nsswitch.conf',
                'etc/ssl/certs/ca-certificates.crt', 'etc/ssl/openssl.cnf', 'usr/bin/sh',
                'usr/lib/ld-linux-aarch64.so.1', 'tmp', 'usr/local/bin/git', 'usr/local/libexec/git-core/git',
                'usr/local/libexec/git-core/git-remote-http', 'usr/local/libexec/git-core/git-remote-https'):
        include(key)
    for key, (member, data) in entries.items():
        if (key.endswith('/copyright') or key.startswith(('usr/share/licenses/', 'usr/share/common-licenses/',
                                                         'usr/local/share/git-core/templates/')) or
                key.startswith(('usr/local/bin/git-', 'usr/local/libexec/git-core/git-')) and member.issym()
                and member.linkname == 'git'):
            include(key)
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w:') as target:
        for key, (member, data) in entries.items():
            if key in chosen:
                target.addfile(member, io.BytesIO(data) if data is not None else None)
    return out.getvalue()


def rebuild(row, payload):
    target = io.BytesIO()
    name = row['name']
    with tarfile.open(fileobj=io.BytesIO(payload), mode='r:') as src, tarfile.open(fileobj=target, mode='w:') as dst:
        index = json.load(src.extractfile('index.json'))
        descriptor, = index['manifests']
        manifest = json.loads(read_blob(src, descriptor))
        conf = manifest['config']
        config = json.loads(read_blob(src, conf))
        if not row['reference'].endswith('@' + descriptor['digest']) or conf['digest'] != row['config']:
            raise ValueError('image identity mismatch')
        inputs = [(read_blob(src, desc), diff) for desc, diff in
                  zip(manifest['layers'], config['rootfs']['diff_ids'], strict=True)]
        if name == 'controller' and len(inputs) == 19:
            for n, path in enumerate(['manager', 'orka-admission', 'provider-auth-proxy', 'scm-egress-proxy',
                                      'compat-router', 'orka-host-agent'], 13):
                with tarfile.open(fileobj=io.BytesIO(uncompressed(*inputs[n])), mode='r:') as tar:
                    if tar.getnames() != [path]:
                        raise ValueError('controller roles changed')
            keep = [*range(14), 16]
        elif name == 'publisher' and len(inputs) == 6:
            raw = git_root(inputs[:4])
            inputs[0] = (zstd.compress(raw, level=18), digest(raw))
            keep = [0, 4, 5]
        else:
            raise ValueError('unexpected local profile')
        layers = []
        for i in keep:
            desc = manifest['layers'][i]
            put_blob(dst, desc, inputs[i][0])
            layers.append(desc)
        manifest['layers'] = layers
        config['rootfs']['diff_ids'] = [inputs[i][1] for i in keep]
        config.pop('history', None)
        put_blob(dst, conf, encode(config))
        put_blob(dst, descriptor, encode(manifest))
        row.update(config=conf['digest'], reference='localhost/orka-local/' + name + '@' + descriptor['digest'])
        descriptor['annotations'] = {'org.opencontainers.image.ref.name': row['reference']}
        add(dst, 'oci-layout', src.extractfile('oci-layout').read())
        add(dst, 'index.json', encode(index))
    return target.getvalue()


def build(source, dest):
    for name, pin in SOURCE.items():
        checked(source / name, pin)
    dest.mkdir(mode=0o700, exist_ok=False)
    rows = json.loads((source / 'images.json').read_bytes())
    values = json.loads((source / 'values.json').read_bytes())
    off = 0
    with (source / 'service.raw').open('rb') as src, (dest / 'service.raw').open('xb') as dst:
        for row in rows:
            if row['stage'] == 'service':
                payload = src.read(row['bytes'])
                if hashlib.sha256(payload).hexdigest() != row['sha256']:
                    raise ValueError('archive pin mismatch')
                rebuilt = rebuild(row, payload)
                dst.write(rebuilt)
                row.update(bytes=len(rebuilt), sha256=hashlib.sha256(rebuilt).hexdigest())
                repository, pin = row['reference'].split('@')
                values[row['name']]['image'].update(repository=repository, digest=pin, pullPolicy='Never')
            row['offset'] = off
            off += row['bytes']
            print(row['name'], row['bytes'])
    (dest / 'values.json').write_bytes(encode(values))
    (dest / 'images.json').write_bytes(encode(rows))


def plan(chart, output):
    import yaml

    checked(chart, CHART)
    with tempfile.TemporaryDirectory() as tmp:
        previous = cold_boot.DATA
        try:
            cold_boot.DATA = Path(tmp)
            renderer = cold_boot.faster_checks()
        finally:
            cold_boot.DATA = previous
        command = ['helm', 'template', 'orka', str(chart), '--namespace', cold_boot.NS, '--include-crds',
                   '-f', str(output / 'values.json'), *renderer[:-2]]
        payloads = []
        for _ in range(2):
            raw = subprocess.run(command, check=True, capture_output=True).stdout
            raw = subprocess.run([sys.executable, renderer[-1]], input=raw, capture_output=True, check=True).stdout
            objects = [obj for obj in yaml.safe_load_all(raw) if obj]
            payloads.append(cold_boot.compile_plan(objects))
    if payloads[0] != payloads[1]:
        raise ValueError('unclassified chart randomness')
    with (output / 'install.json').open('xb') as dest:
        dest.write(encode(payloads[0]))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('chart', type=Path)
    parser.add_argument('out', type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    build(args.source, args.out)
    plan(args.chart, args.out)
