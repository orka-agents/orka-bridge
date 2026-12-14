"""Throwaway ARM64 guest benchmark. No Bridge readiness journal or model operations."""
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = Path('/opt/bridge/k3s-lab')
K3S = str(ROOT / 'k3s')
DATA = Path('/var/lib/bridge/k3s-lab')
CONFIG = '/run/bridge-k3s.yaml'
LOG = Path('/var/log/bridge-lab-times')
NS = 'orka-system'
ROLLOUTS = [('kube-system', 'coredns'), (NS, 'orka-api-controller'),
            (NS, 'orka-api-workspace-publisher'), (NS, 'orka-api-scm-egress-proxy')]
ENV = dict(PATH='/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin', HOME='/root', KUBECONFIG=CONFIG, K3S_DATA_DIR=str(DATA),
           CRI_CONFIG_FILE=str(DATA / "agent/etc/crictl.yaml"), CONTAINER_RUNTIME_ENDPOINT="unix:///run/k3s/containerd/containerd.sock")


def mark(event):
    with LOG.open('a') as f:
        print(round(time.monotonic(), 3), event, file=f, flush=True)


def run(*args, check=True, timeout=60):
    p = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, env=ENV, timeout=timeout)
    if p.returncode:
        if check:
            mark('failed-' + Path(args[0]).name + '-' + str(p.returncode))
            raise ValueError('command refused')
        return b''
    return p.stdout


def kube(*args):
    return run(K3S, 'kubectl', '--request-timeout=4s', *args, check=False, timeout=10)


def wait(label, ok, seconds=90):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if ok():
            mark(label)
            return
        time.sleep(0.4)
    mark('timeout-' + label)
    raise TimeoutError


def fetch(rows, stage):
    paths = []
    with open('/dev/vdc', 'rb') as stream:
        for row in rows:
            if row['stage'] != stage:
                continue
            stream.seek(row['offset'])
            path = DATA / (row['name'] + '.tar')
            size = row['bytes']
            h = hashlib.sha256()
            with path.open('xb') as dst:
                while size:
                    block = stream.read(min(size, 1024 * 1024))
                    if not block:
                        raise ValueError('stage is truncated')
                    size -= len(block)
                    h.update(block)
                    dst.write(block)
            if h.hexdigest() != row['sha256']:
                raise ValueError('stage identity mismatch')
            paths.append((path, row))
    mark(stage + '-verified')
    return paths


def import_one(pair):
    path, row = pair
    run(K3S, 'ctr', '--namespace', 'k8s.io', 'images', 'import', '--digests', str(path))
    check_image(row)
    path.unlink()


def check_image(row):
    def exact():
        raw = run(K3S, 'crictl', 'inspecti', '-o', 'json', row['reference'], check=False)
        if not raw:
            return False
        status = json.loads(raw)['status']
        return status['id'] == row['config'] and row['reference'] in status['repoDigests']
    wait(row['name'], exact, 15)


def nodes_ready():
    nodes = json.loads(kube('get', 'nodes', '-o', 'json') or b'{}').get('items', [])
    return len(nodes) == 1 and any(c.get('type') == 'Ready' and c.get('status') == 'True'
                                   for c in nodes[0]['status']['conditions'])


def orka_ready():
    answer = kube('get', '--raw=/api/v1/namespaces/orka-system/services/http:orka-api:api/proxy/readyz')
    return bool(answer) and json.loads(answer).get('status') == 'ok'


def verify():
    def bound():
        claims = json.loads(kube('-n', NS, 'get', 'pvc', '-o', 'json') or b'{}').get('items', [])
        if {c['metadata']['name'] for c in claims} != {'orka-api-store', 'orka-api-workspace-publisher'}:
            return False
        return all(c.get('status', {}).get('phase') == 'Bound' for c in claims)
    wait('volumes', bound, 55)
    for ns, name in ROLLOUTS:
        run(K3S, 'kubectl', '-n', ns, 'rollout', 'status', 'deployment/' + name, '--timeout=60s', timeout=70)
        mark('rollout-' + name)
    wait('orka-api-ready', orka_ready)
    if kube('get', '--raw=/readyz').strip() != b'ok' or not nodes_ready() or not bound():
        raise ValueError('cluster unhealthy')


def stage_mode(disk, service_bytes, total_bytes):
    size = disk.seek(0, os.SEEK_END)
    if size in (service_bytes, total_bytes):
        return size == total_bytes, False
    if size == total_bytes + 512:
        disk.seek(total_bytes)
        if disk.read(512) == b'bridge-lab-prebind-v1'.ljust(512, b'\0'):
            return True, True
    raise ValueError('unknown stage disk layout')


def prepare_storage():
    objects = [
        dict(apiVersion='storage.k8s.io/v1', kind='StorageClass', metadata=dict(name='lab-local'),
             provisioner='kubernetes.io/no-provisioner', volumeBindingMode='Immediate'),
        dict(apiVersion='v1', kind='Namespace', metadata=dict(name=NS)),
    ]
    host = dict(key='kubernetes.io/hostname', operator='In', values=['bridge-lab'])
    affinity = dict(required=dict(nodeSelectorTerms=[dict(matchExpressions=[host])]))
    for name, capacity in [('store', '1Gi'), ('workspace-publisher', '2Gi')]:
        folder = DATA / ('local-' + name)
        folder.mkdir(mode=0o700)
        os.chown(folder, 65532, 65532)
        claim_name = 'orka-api-' + name
        volume = 'lab-' + name
        spec = dict(capacity=dict(storage=capacity), accessModes=['ReadWriteOnce'], storageClassName='lab-local',
                    persistentVolumeReclaimPolicy='Retain', local=dict(path=str(folder)), nodeAffinity=affinity,
                    claimRef=dict(namespace=NS, name=claim_name))
        objects.append(dict(apiVersion='v1', kind='PersistentVolume', metadata=dict(name=volume), spec=spec))
        meta = dict(name=claim_name, namespace=NS, labels={'app.kubernetes.io/managed-by': 'Helm'},
                    annotations={'meta.helm.sh/release-name': 'orka', 'meta.helm.sh/release-namespace': NS})
        claim = dict(accessModes=['ReadWriteOnce'], storageClassName='lab-local', volumeName=volume,
                     resources=dict(requests=dict(storage=capacity)))
        objects.append(dict(apiVersion='v1', kind='PersistentVolumeClaim', metadata=meta, spec=claim))
    path = DATA / 'local-volumes.json'
    path.write_text(json.dumps(dict(apiVersion='v1', kind='List', items=objects)))
    run(K3S, 'kubectl', 'create', '-f', str(path))
    mark('storage-prepared')


def faster_checks():
    renderer = DATA / 'probe-cadence'
    renderer.write_text(r'''#!/usr/bin/python3
import re
import sys

head, source, body = sys.stdin.read().partition('# Source: orka/templates/deployment.yaml')
doc, end, tail = body.partition('\n---')
before, flag, after = doc.partition('readinessProbe:')
match = re.search(r'(?m)^ {0,10}[^ \n]', after)
cut = match.start() if match else len(after)
probe, rest = after[:cut], after[cut:]
if not source or not flag or 'path: /readyz' not in probe:
    sys.exit(2)
for field, old in [('initialDelaySeconds', 5), ('periodSeconds', 10)]:
    probe, count = re.subn(r'(?m)^( +%s: )%d$' % (field, old), r'\g<1>1', probe)
    if count != 1:
        sys.exit(2)
init = """      initContainers:
        - name: publisher-ready
          image: docker.io/rancher/mirrored-library-busybox:1.38.0
          imagePullPolicy: Never
          securityContext:
            allowPrivilegeEscalation: false
            capabilities: {drop: ["ALL"]}
            readOnlyRootFilesystem: true
            runAsNonRoot: true
            runAsUser: 65532
            seccompProfile: {type: RuntimeDefault}
          command: ["sh", "-ec"]
          args:
            - |
              for i in $(seq 1 40); do
                wget -T 1 -q -O /dev/null http://orka-api-workspace-publisher:8080/v1/health && exit 0
                sleep 0.25
              done
              exit 1
"""
if before.count('      containers:\n') != 1 or 'initContainers:' in before:
    sys.exit(2)
before = before.replace('      containers:\n', init + '      containers:\n')
adjusted = head + source + before + flag + probe + rest + end + tail
for name, health in [('publisher', '/v1/health'), ('scm-egress-proxy', '/readyz')]:
    prefix, section, remains = adjusted.partition('# Source: orka/templates/' + name + '-deployment.yaml')
    doc, end, tail = remains.partition('\n---')
    start, flag, rest = doc.partition('readinessProbe:\n')
    readiness, live, _ = rest.partition('livenessProbe:')
    if not live or 'periodSeconds:' in readiness:
        sys.exit(2)
    if not section or not flag or not rest.startswith('            httpGet: {path: ' + health + ','):
        sys.exit(2)
    adjusted = prefix + section + start + flag + '            periodSeconds: 1\n' + rest + end + tail
sys.stdout.write(adjusted)
''')
    renderer.chmod(0o700)
    return ['--set', 'store.persistence.storageClass=lab-local,publisher.persistence.storageClass=lab-local',
            '--set', 'controller.startupProbe.periodSeconds=1,controller.startupProbe.failureThreshold=600',
            '--post-renderer', str(renderer)]


def current_workloads():
    raw = run(K3S, 'crictl', 'ps', '-o', 'json', check=False, timeout=5)
    active = {c['id'] for c in json.loads(raw or b'{}').get('containers', []) if c['state'] == 'CONTAINER_RUNNING'}
    for namespace, prefix in ROLLOUTS:
        pods = json.loads(kube('-n', namespace, 'get', 'pods', '-o', 'json') or b'{}').get('items', [])
        selected = [p for p in pods if p['metadata']['name'].startswith(prefix + '-')
                    and not p['metadata'].get('deletionTimestamp')]
        if not selected:
            return False
        for pod in selected:
            states = pod.get('status', {}).get('containerStatuses', [])
            if not states or not all(c.get('ready') and c.get('containerID', '').removeprefix('containerd://') in active
                                     for c in states):
                return False
    return True


def verify_restart(rows):
    current = Path('/proc/sys/kernel/random/boot_id').read_bytes().strip()
    wait('node-ready', lambda: nodes_ready() and
         kube('get', 'node', 'bridge-lab', '-o', 'jsonpath={.status.nodeInfo.bootID}').strip() == current, 55)
    with ThreadPoolExecutor(max_workers=4) as pool:
        checks = [pool.submit(check_image, row) for row in rows]
        checks.append(pool.submit(wait, 'live-pods', current_workloads, 90))
        verify()
        for check in checks:
            check.result()
    mark('all-images-and-orka-ready')


LAB_PORT = Path('/dev/virtio-ports/ai.orka.bridge.lab')


def answer_challenge(channel, rows):
    challenge = bytearray()
    while len(challenge) < 24:
        data = channel.read(24 - len(challenge))
        if not data:
            raise ConnectionError('console disconnected')
        challenge.extend(data)
    now, = struct.unpack('>d', challenge[:8])
    delta = now - time.time()
    if not -2 <= delta <= 300:
        raise ValueError('clock difference outside lab window')
    if delta > 0:
        time.clock_settime(time.CLOCK_REALTIME, now)
    verify_restart(rows)
    response = bytes(challenge) + struct.pack('>d', time.time())
    if channel.write(response) != len(response):
        raise ValueError('short lab response')


def serve_health():
    if not (DATA / 'lab-installed').is_file() or not LAB_PORT.is_char_device():
        raise ValueError('requires an installed disposable lab')
    rows = json.loads((ROOT / 'images.json').read_bytes())
    reconnect = False
    for _ in range(40):
        try:
            with LAB_PORT.open('r+b', buffering=0) as channel:
                if reconnect:
                    run('systemctl', 'restart', 'bridge-guest.service')
                if channel.write(b'V') != 1:
                    raise ConnectionError('short lab greeting')
                reconnect = True
                while True:
                    answer_challenge(channel, rows)
        except OSError as exc:
            if not isinstance(exc, ConnectionError) and exc.errno not in (errno.ENODEV, errno.EIO, errno.ENOENT):
                raise
            time.sleep(0.05)
    raise TimeoutError('too many lab reconnections')


def main():
    os.umask(0o077)
    if Path('/sys/block/vdc/serial').read_text().strip() != 'bridge-staging':
        raise ValueError('requires the laboratory stage disk')
    if Path('/var/lib/bridge/bootstrap.json').exists() or not os.path.ismount('/var/lib/bridge'):
        raise ValueError('requires disposable lab state')
    rows = json.loads((ROOT / 'images.json').read_bytes())
    service_bytes = sum(r['bytes'] for r in rows if r['stage'] == 'service')
    total_bytes = sum(r['bytes'] for r in rows)
    with open('/dev/vdc', 'rb') as disk:
        full, prebind = stage_mode(disk, service_bytes, total_bytes)
    prepared = DATA / 'lab-installed'
    restarting = prebind and prepared.is_file() and prepared.read_bytes() == b'prebind-v1'
    if not restarting:
        DATA.mkdir(mode=0o700)
    LOG.write_text('')
    mark('begin')
    run('ip', 'link', 'add', 'lab0', 'type', 'dummy')
    run('ip', 'addr', 'add', '192.0.2.2/24', 'dev', 'lab0')
    run('ip', 'link', 'set', 'lab0', 'up')
    run('ip', 'route', 'add', 'default', 'dev', 'lab0', 'metric', '1')
    images = DATA / 'agent/images'
    if not restarting:
        images.mkdir(parents=True)
        shutil.copyfile(ROOT / 'system.tar', images / 'system.tar')
    options = ['--kube-controller-manager-arg=pvclaimbinder-sync-period=1s'] if prebind else []
    run('systemd-run', '--unit=bridge-k3s-lab', '--property=Delegate=yes', '--property=StandardOutput=null',
        '--property=StandardError=null', K3S, 'server', '--node-name=bridge-lab', '--data-dir', str(DATA),
        '--write-kubeconfig', CONFIG, '--write-kubeconfig-mode=0600', '--node-ip=192.0.2.2',
        '--bind-address=192.0.2.2', '--advertise-address=192.0.2.2', '--flannel-iface=lab0',
        '--flannel-backend=host-gw', '--disable=traefik,servicelb,metrics-server', '--disable-helm-controller', *options)
    mark('server-started')
    services = [] if restarting else fetch(rows, 'service')
    wait('runtime', lambda: Path('/run/k3s/containerd/containerd.sock').exists() and
         run(K3S,'crictl','info',check=False,timeout=4), 15)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(import_one, item) for item in services]
        wait('kube-api', lambda: kube('get', '--raw=/readyz').strip() == b'ok', 60)
        if restarting:
            verify_restart(rows)
            return
        if prebind:
            prepare_storage()
        else:
            wait('node-ready', nodes_ready, 60)
            for job in jobs:
                job.result()
        mark('install-start')
        overrides = faster_checks() if prebind else []
        run('helm', 'install', 'orka', str(ROOT / 'chart.tgz'), '--create-namespace', '-n', NS,
            '--kubeconfig', CONFIG, '-f', str(ROOT / 'values.json'), *overrides, timeout=100)
        mark('installed')
        if prebind:
            wait('node-ready', nodes_ready, 60)
            for job in jobs:
                job.result()
        jobs = []
        if full:
            jobs = [pool.submit(import_one, item) for item in fetch(rows, 'worker')]
        verify()
        for j in jobs:
            j.result()
        if prebind:
            prepared.write_bytes(b'prebind-v1')
            if LAB_PORT.is_char_device():
                run('systemd-run', '--unit=bridge-lab-check', '--property=StandardOutput=null',
                    '--property=StandardError=null', '/usr/bin/python3', str(Path(__file__).resolve()), 'check-lab')
        mark('all-images-and-orka-ready' if full else 'service-only')


if __name__ == '__main__':
    try:
        if sys.argv[1:] == ['check-lab']:
            serve_health()
        else:
            main()
    except Exception as e:
        mark(type(e).__name__)
        raise SystemExit(1)
