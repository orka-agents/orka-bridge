"""Derive local ARM64 OCI images from the verified lab packs and retain detached symbols."""
import argparse
from compression import zstd
import copy
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile

from prepare import add, checked

SOURCE = {
    'images.json': 'aba08b415e13feb8531e23490e8423085ccdc955fe4e1cb90a44cdfa35a4c981',
    'values.json': 'af1d77fb366e1a49f91d6a242f1bf9fc15eee765d8c023a821fd66c4ba446968',
    'service.raw': '30dfbe73aad2fcd694fa882cdcb3c4a7f6de4a9fb90b4db5ee3394a5ac49acb3',
    'worker.raw': '55dfb5f3190a906b756b4587b8e6b02e194112b154bfeb92e21bda92a9850ab5',
}
TARGETS = {
    'controller': {'manager', 'orka-admission', 'provider-auth-proxy', 'scm-egress-proxy', 'compat-router', 'orka-host-agent'},
    'publisher': {'usr/local/bin/git', 'usr/local/bin/git-shell', 'usr/local/bin/scalar'},
    'ai-worker': {'worker'},
    'general-worker': {'worker'},
}
LAYER = 'application/vnd.oci.image.layer.v1.tar'


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':')).encode()


def digest(data):
    return 'sha256:' + hashlib.sha256(data).hexdigest()


def read_blob(archive, desc):
    path = 'blobs/' + desc['digest'].replace(':', '/')
    data = archive.extractfile(path).read()
    if len(data) != desc['size'] or digest(data) != desc['digest']:
        raise ValueError('input descriptor mismatch')
    return data


def put_blob(archive, desc, data):
    desc.update(size=len(data), digest=digest(data))
    add(archive, 'blobs/' + desc['digest'].replace(':', '/'), data)


def strip_elf(data, tool, symbols):
    if data[:6] != b'\x7fELF\x02\x01' or data[18:20] != b'\xb7\x00':
        raise ValueError('expected little-endian AArch64 ELF')
    key = hashlib.sha256(data).hexdigest()
    debug = symbols / (key + '.debug')
    with tempfile.TemporaryDirectory(dir=symbols) as tmp:
        src, out = Path(tmp) / 'input', Path(tmp) / 'stripped'
        src.write_bytes(data)
        if not debug.exists():
            subprocess.run([tool, '--only-keep-debug', src, debug], check=True)
        subprocess.run([tool, '--strip-unneeded', src, out], check=True)
        result = out.read_bytes()
        if len(result) >= len(data) or result[:20] != data[:20] or not debug.stat().st_size:
            raise ValueError('unexpected ELF output')
        return result, key


def shrink_layer(who, raw, tool, symbols, files):
    out = io.BytesIO()
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:') as src, tarfile.open(fileobj=out, mode='w:') as dst:
        for member in src:
            entry = copy.copy(member)
            payload = src.extractfile(member) if entry.isfile() else None
            target = entry.name in TARGETS[who]
            if who == 'publisher' and entry.name.startswith('usr/local/libexec/git-core/'):
                target = entry.size > 1_000_000
            if target and entry.isfile():
                stripped, key = strip_elf(payload.read(), tool, symbols)
                files[entry.name] = {'original': key, 'stripped': hashlib.sha256(stripped).hexdigest()}
                entry.size = len(stripped)
                payload = io.BytesIO(stripped)
            dst.addfile(entry, payload)
    return out.getvalue()


def derive(row, data, tool, symbols, files):
    who = row['name']
    target = io.BytesIO()
    repository = 'localhost/orka-lab/' + who
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as src, tarfile.open(fileobj=target, mode='w:') as dst:
        index = json.load(src.extractfile('index.json'))
        desc, = index['manifests']
        if not row['reference'].endswith('@' + desc['digest']):
            raise ValueError('manifest not pinned')
        manifest = json.loads(read_blob(src, desc))
        conf = manifest['config']
        config = json.loads(read_blob(src, conf))
        if conf['digest'] != row['config'] or config['architecture'] != 'arm64' or config['os'] != 'linux':
            raise ValueError('unexpected image identity')
        diffs = config['rootfs']['diff_ids']
        if len(diffs) != len(manifest['layers']):
            raise ValueError('layer list mismatch')
        for i, layer in enumerate(manifest['layers']):
            blob = read_blob(src, layer)
            if layer['size'] >= 1_000_000:
                raw = gzip.decompress(blob)
                if digest(raw) != diffs[i]:
                    raise ValueError('layer diff ID mismatch')
                count = len(files)
                rebuilt = shrink_layer(who, raw, tool, symbols, files)
                if len(files) != count:
                    raw = rebuilt
                diffs[i] = digest(raw)
                layer['mediaType'] = LAYER + '+zstd'
                blob = zstd.compress(raw, level=16)
            put_blob(dst, layer, blob)
        if not TARGETS[who].issubset(files):
            raise ValueError('missing executable')
        put_blob(dst, conf, encode(config))
        put_blob(dst, desc, encode(manifest))
        row.update(config=conf['digest'], reference=repository + '@' + desc['digest'])
        desc['annotations'] = {'org.opencontainers.image.ref.name': row['reference']}
        add(dst, 'oci-layout', src.extractfile('oci-layout').read())
        add(dst, 'index.json', encode(index))
    return target.getvalue()


def build(source, output, tool):
    for name, pin in SOURCE.items():
        checked(source / name, pin)
    rows = json.loads((source / 'images.json').read_bytes())
    values = json.loads((source / 'values.json').read_bytes())
    images = {'controller': values['controller'], 'publisher': values['publisher'],
              'ai-worker': values['workers']['ai'], 'general-worker': values['workers']['general']}
    output.mkdir(mode=0o700, exist_ok=False)
    symbols = output / 'symbols'
    symbols.mkdir(mode=0o700)
    files = {}
    offset = 0
    for stage in ('service', 'worker'):
        with (source / (stage + '.raw')).open('rb') as src, (output / (stage + '.raw')).open('xb') as dst:
            for row in rows:
                if row['stage'] != stage:
                    continue
                who = row['name']
                data = src.read(row['bytes'])
                if hashlib.sha256(data).hexdigest() != row['sha256']:
                    raise ValueError('archive mismatch')
                if who in TARGETS:
                    files[who] = {}
                    data = derive(row, data, tool, symbols, files[who])
                    repo, pin = row['reference'].split('@')
                    images[who]['image'].update(repository=repo, digest=pin, pullPolicy='Never')
                print(who, row['bytes'], '->', len(data), flush=True)
                row.update(offset=offset, bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
                dst.write(data)
                offset += len(data)
    values.pop('kmx', None)
    (output / 'values.json').write_bytes(encode(values))
    (output / 'images.json').write_bytes(encode(rows))
    (symbols / 'index.json').write_bytes(encode(files))
    for name in SOURCE:
        with (output / name).open('rb') as f:
            print(name, (output / name).stat().st_size, hashlib.file_digest(f, 'sha256').hexdigest())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--objcopy', required=True)
    args = parser.parse_args()
    os.umask(0o077)
    build(args.source, args.output, args.objcopy)
