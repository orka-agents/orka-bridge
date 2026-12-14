"""Build a reduced, pinned AI runtime archive from the disposable ARM64 lab inputs."""
from compression import zstd
import hashlib
import io
import json
import posixpath
import tarfile

from compact import dependencies, uncompressed
from delivery import ARCHIVES
from prepare import add
from slim import digest, encode, put_blob, read_blob, LAYER

COMMANDS = frozenset("""
sh dash bash env true false cat cp mv rmdir rm mkdir chmod chown ln ls sort head tail date
mktemp touch find dirname basename readlink realpath grep egrep fgrep sed mawk awk tr id
cut wc cmp du df uname pwd xargs tee echo printf tar gzip gunzip openssl sha256sum sha512sum
dd expr test [ sleep timeout stat whoami hostname node nodejs acorn js corepack
""".split())


def selected(path):
    if path.startswith('usr/local/lib/python3.14/lib-dynload/_tkinter.'):
        return False
    if path.startswith(('etc/apt/', 'etc/dpkg/', 'etc/cron.', 'etc/init.d/', 'etc/rc')):
        return False
    if path.startswith(('usr/local/', 'etc/', 'usr/share/nodejs/', 'usr/share/javascript/',
                        'usr/share/zoneinfo/', 'usr/share/doc/', 'usr/share/common-licenses/',
                        'usr/share/ca-certificates/', 'usr/lib/ssl/', 'usr/lib/locale/',
                        'usr/lib/aarch64-linux-gnu/ossl-modules/', 'home/', 'tmp/')):
        return True
    if path.startswith('usr/bin/'):
        return path[8:] in COMMANDS
    if path.startswith('usr/lib/aarch64-linux-gnu/libnss_'):
        return True
    return path in ('bin', 'sbin', 'lib', 'usr/lib/ld-linux-aarch64.so.1', 'usr/sbin', 'dev',
                    'tmp', 'root', 'run', 'var', 'var/tmp', 'home', 'proc', 'sys', 'workspace', 'worker')


def contents(layers):
    entries = {}
    for layer in layers:
        with tarfile.open(fileobj=io.BytesIO(layer), mode='r:') as tar:
            for node in tar:
                path = posixpath.normpath(node.name)
                if path.startswith(('/', '../')) or path == '..':
                    raise ValueError('invalid layer path')
                name = posixpath.basename(path)
                if name.startswith('.wh.'):
                    if not path.startswith('var/lib/apt/lists/'):
                        raise ValueError('unrecognized whiteout')
                    continue
                entries[path] = (node, tar.extractfile(node).read() if node.isfile() else None)
    return entries


def runtime(entries):
    keep = set()
    libraries = ('usr/lib/aarch64-linux-gnu/', 'usr/local/lib/', 'usr/lib/')

    def include(path):
        if path in keep or path in ('', '.'):
            return
        node, data = entries[path]
        keep.add(path)
        parent = posixpath.dirname(path)
        if parent in entries:
            include(parent)
        if node.issym() or node.islnk():
            target = posixpath.normpath(posixpath.join(parent if node.issym() else '', node.linkname)).lstrip('/')
            if target.startswith('lib/'):
                target = 'usr/' + target
            if target in entries:
                include(target)
        if data and data.startswith(b'\x7fELF'):
            for lib in dependencies(data):
                match = next((prefix + lib for prefix in libraries if prefix + lib in entries), None)
                if not match:
                    raise ValueError('unresolved library ' + lib)
                include(match)
    for path in entries:
        if selected(path):
            include(path)
    for required in ('usr/bin/node', 'usr/bin/sh', 'usr/local/bin/python3', 'tmp/orka-exec', 'worker'):
        if required not in keep:
            raise ValueError('required file absent ' + required)
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w:') as dst:
        for path, (node, data) in entries.items():
            if path in keep:
                if node.islnk() and node.linkname not in keep:
                    raise ValueError('missing hardlink target')
                dst.addfile(node, io.BytesIO(data) if data is not None else None)
    return out.getvalue()


def derive(data):
    length, pin = ARCHIVES['ai-worker']
    if len(data) != length or hashlib.sha256(data).hexdigest() != pin:
        raise ValueError('unexpected source worker')
    output = io.BytesIO()
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as src, tarfile.open(fileobj=output, mode='w:') as dst:
        index = json.load(src.extractfile('index.json'))
        desc, = index['manifests']
        manifest = json.loads(read_blob(src, desc))
        conf = manifest['config']
        config = json.loads(read_blob(src, conf))
        layers = (uncompressed(read_blob(src, layer), diff)
                  for layer, diff in zip(manifest['layers'], config['rootfs']['diff_ids'], strict=True))
        raw = runtime(contents(layers))
        layer = dict(mediaType=LAYER + '+zstd')
        put_blob(dst, layer, zstd.compress(raw, level=18))
        manifest['layers'] = [layer]
        config['rootfs']['diff_ids'] = [digest(raw)]
        config.pop('history', None)
        put_blob(dst, conf, encode(config))
        put_blob(dst, desc, encode(manifest))
        ref = 'localhost/orka-lab/ai-worker@' + desc['digest']
        desc['annotations'] = {'org.opencontainers.image.ref.name': ref}
        add(dst, 'oci-layout', src.extractfile('oci-layout').read())
        add(dst, 'index.json', encode(index))
    return output.getvalue(), ref, conf['digest']
