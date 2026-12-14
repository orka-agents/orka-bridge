"""Assemble a local-only DNS image and retain the k3s service and policy definitions."""
import argparse
from compression import zstd
import hashlib
import io
from pathlib import Path
import tarfile

from prepare import add, checked
from slim import encode, digest, LAYER

MANIFEST = 'dff5071b9464e57f76a1844b22baf70ca35dce65b3b1def62f808b61213390a5'
BINARY = 'bcd5d44c0057c6cae1e982173c2b4337dc148ed4b2d9b0482cb068a21f26718f'


def build(binary, manifest, dest):
    import yaml

    executable = checked(binary, BINARY).read_bytes()
    objects = list(yaml.safe_load_all(checked(manifest, MANIFEST).read_bytes()))
    layer = io.BytesIO()
    with tarfile.open(fileobj=layer, mode='w:') as target:
        add(target, 'coredns', executable, 0o755)
    data = layer.getvalue()
    blob = zstd.compress(data, level=18)
    conf = encode(dict(os='linux', architecture='arm64', rootfs=dict(type='layers', diff_ids=[digest(data)]),
                       config=dict(Entrypoint=['/coredns'], User='65532:65532')))
    def descriptor(mime, value):
        return dict(mediaType=mime, digest=digest(value), size=len(value))
    mime = 'application/vnd.oci.image.manifest.v1+json'
    image = encode(dict(schemaVersion=2, mediaType=mime,
                        config=descriptor('application/vnd.oci.image.config.v1+json', conf),
                        layers=[descriptor(LAYER + '+zstd', blob)]))
    desc = descriptor(mime, image)
    name = 'localhost/orka-local/coredns:v1.15.0'
    desc['annotations'] = {'io.containerd.image.name': name, 'org.opencontainers.image.ref.name': name}
    with tarfile.open(dest / 'dns.tar', mode='x:') as dst:
        for payload in (image, conf, blob):
            add(dst, 'blobs/sha256/' + hashlib.sha256(payload).hexdigest(), payload)
        add(dst, 'oci-layout', encode({'imageLayoutVersion': '1.0.0'}))
        add(dst, 'index.json', encode(dict(schemaVersion=2, manifests=[desc])))
    deployment, = [o for o in objects if o['kind'] == 'Deployment']
    container, = deployment['spec']['template']['spec']['containers']
    container.update(image=name, imagePullPolicy='Never')
    container['readinessProbe']['periodSeconds'] = 1
    config, = [o for o in objects if o['kind'] == 'ConfigMap']
    config['data'].setdefault('NodeHosts', '')
    (dest / 'dns.json').write_bytes(encode(dict(apiVersion='v1', kind='List', items=objects)))
    (dest / 'dns-id.json').write_bytes(encode(dict(name='dns-image', reference=name.split(':')[0] + '@' + digest(image),
                                                  config=digest(conf))))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('binary', 'manifest', 'output'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    build(args.binary, args.manifest, args.output)
