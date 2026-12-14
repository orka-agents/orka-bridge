"""Build offline ARM64 experiment artifacts from the pinned Bridge bundle and k3s release."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import shutil
import tarfile

K3S = '089e966dccae8165de3903b19e794b6fa64e5a23a8d9c891d2ad871c7d0daf09'
AIRGAP = '4a16e634e253237bd05d23de73a5b5382b5f7c225f81fe109fa9a5d42ba05926'
PROFILE = '20647cab1e653394fe7466608a08dd816f05d1a44bc8a8598fa478f7e20fc8f5'
INPUTS = '81dfe5af37e9c3821dc171c7b3291a9a15d65fe0686bb9b60fd8f1d035ced4ae'
SYSTEM = {'local-path-provisioner', 'mirrored-coredns-coredns', 'mirrored-library-busybox', 'mirrored-pause'}
SERVICES = ('controller', 'publisher')
WORKERS = ('ai-worker', 'general-worker', 'session-loader', 'vekil', 'model-launcher')


def checked(path, digest):
    with path.open('rb') as f:
        if hashlib.file_digest(f, 'sha256').hexdigest() != digest:
            raise ValueError('hash mismatch for ' + path.name)
    return path


def add(archive, name, data, mode=0o644):
    entry = tarfile.TarInfo(name)
    entry.size = len(data)
    entry.mode = mode
    archive.addfile(entry, io.BytesIO(data))


def system_images(source, target):
    with tarfile.open(source, 'r:') as src, tarfile.open(target, 'w') as dst:
        index = json.load(src.extractfile('index.json'))
        wanted = set()
        names = set()
        def visit(entry):
            algorithm, hash_ = entry['digest'].split(':')
            if algorithm != 'sha256' or len(hash_) != 64:
                raise ValueError('unexpected digest format')
            name = 'blobs/sha256/' + hash_
            if name in wanted:
                return
            data = src.extractfile(name).read()
            if len(data) != entry['size'] or hashlib.sha256(data).hexdigest() != hash_:
                raise ValueError('invalid system image')
            wanted.add(name)
            add(dst, name, data)
            if entry['mediaType'].endswith('json'):
                obj = json.loads(data)
                for child in obj.get('manifests', []):
                    plat = child.get('platform', {})
                    if plat.get('architecture') == 'arm64' and plat.get('os') == 'linux':
                        visit(child)
                if 'config' in obj and 'layers' in obj:
                    visit(obj['config'])
                for layer in obj.get('layers', []):
                    visit(layer)
        selected = []
        for row in index['manifests']:
            repo = row['annotations']['io.containerd.image.name'].split(':')[0]
            name = repo.split('/')[-1]
            if repo == 'docker.io/rancher/' + name and name in SYSTEM:
                visit(row)
                selected.append(row)
                names.add(name)
        if names != SYSTEM or len(selected) != len(names):
            raise ValueError('unexpected system image set')
        add(dst, 'index.json', json.dumps(dict(index, manifests=selected)).encode())
        add(dst, 'oci-layout', src.extractfile('oci-layout').read())


def prepare(source, bundle, output):
    binary = checked(source / 'k3s-arm64', K3S)
    images = checked(source / 'k3s-airgap-images-arm64.tar', AIRGAP)
    values = json.loads(checked(source / 'kprofile.json', PROFILE).read_bytes())['install']
    lock = json.loads(checked(bundle / 'inputs.json', INPUTS).read_bytes())
    if lock['kmxProfileSha256'] != PROFILE:
        raise ValueError('wrong offline profile')
    chart = checked(bundle / 'chart.tgz', values['chart']['sha256'])
    overrides = values['values']['arm64']
    overrides['kmx'] = {'offlineProfileSha256': PROFILE}
    components = {c['name']: c for c in lock['components']}
    output.mkdir(exist_ok=False)
    system_images(images, output / 'system.tar')
    plan = []
    offset = 0
    for stage, names in [('service', SERVICES), ('worker', WORKERS)]:
        with (output / (stage + '.raw')).open('xb') as out:
            for name in names:
                row = components[name]
                path = checked(bundle / row['archive'], row['archiveSha256'])
                with path.open('rb') as stream:
                    shutil.copyfileobj(stream, out)
                n = path.stat().st_size
                plan.append(dict(stage=stage, name=name, bytes=n, offset=offset, sha256=row['archiveSha256'],
                                 reference=row['repository'] + '@' + row['manifestDigest'], config=row['configDigest']))
                offset += n
    with tarfile.open(output / 'base.tar', 'w') as out:
        add(out, 'k3s', binary.read_bytes(), 0o755)
        add(out, 'system.tar', (output / 'system.tar').read_bytes())
        add(out, 'chart.tgz', chart.read_bytes())
        add(out, 'values.json', json.dumps(overrides, sort_keys=True).encode())
        add(out, 'images.json', json.dumps(plan, sort_keys=True).encode())
    print([(p.name, p.stat().st_size) for p in sorted(output.iterdir())])


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('source', 'bundle', 'output'):
        p.add_argument(name, type=Path)
    args = p.parse_args()
    prepare(args.source, args.bundle, args.output)
