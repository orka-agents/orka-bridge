"""Throwaway ARM64 guest benchmark. No Bridge readiness journal or model operations."""
import errno
import hashlib
import json
import mmap
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import time
from contextlib import nullcontext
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
        time.sleep(0.15)
    mark('timeout-' + label)
    raise TimeoutError


class StageReader:
    def __init__(self, fd, buffer):
        self.fd = fd
        self.buffer = buffer

    def read(self, count):
        n = os.readv(self.fd, [memoryview(self.buffer)[:count]])
        return self.buffer[:n]


def receive(stream, row):
    path = DATA / (row['name'] + '.tar')
    size = row['bytes']
    digest = hashlib.sha256()
    with path.open('xb') as dst:
        while size:
            block = stream.read(min(size, 1024 * 1024))
            if not block:
                raise ValueError('stage is truncated')
            size -= len(block)
            digest.update(block)
            dst.write(block)
    if digest.hexdigest() != row['sha256']:
        raise ValueError('stage identity mismatch')
    return path, row


def direct(path, flags):
    return os.open(path, flags | os.O_DIRECT)


def imports(pool, stream, rows, stage, streaming, runtime):
    jobs = []
    for row in rows:
        if row['stage'] != stage:
            continue
        if streaming:
            if stream.write(b'D') != 1:
                raise ConnectionError('archive request failed')
            if stream.read(1) != b'A':
                raise ConnectionError('archive transfer failed')
        with open('/dev/vdc', 'rb', buffering=0, opener=direct) as disk, mmap.mmap(-1, 1 << 20) as buf:
            disk.seek(row['offset'])
            item = receive(StageReader(disk.fileno(), buf), row)
        runtime.result()
        jobs.append(pool.submit(import_one, item))
    mark(stage + '-verified')
    return jobs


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
    disk.seek(max(size - 512, 0))
    tag = disk.read(512)
    if size == total_bytes + 512:
        for kind in ('full', 'service', 'general', 'ai'):
            if tag == ('bridge-stream-' + kind).encode().ljust(512, b'\0'):
                return kind, True
    if size in (service_bytes + 512, total_bytes + 512) and tag == b'bridge-lab-prebind-v1'.ljust(512, b'\0'):
        return ('full' if size == total_bytes + 512 else 'service'), False
    raise ValueError('unknown stage disk layout')


def selection(rows, mode):
    if mode == 'service':
        return [r for r in rows if r['stage'] == 'service']
    if mode in ('general', 'ai'):
        return [r for r in rows if not r['name'].endswith('-worker') or r['name'] == mode + '-worker']
    if mode != 'full':
        raise ValueError('invalid stage selection')
    return rows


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
                timeout 1 wget -T 1 -q -O /dev/null http://orka-api-workspace-publisher.orka-system.svc.cluster.local.:8080/v1/health && exit 0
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


FIELDS = {
    'orka-api-acp-artifact-capability': ['capability-secret'],
    'orka-api-workspace-publisher-auth': ['controller-token', 'operation-capability-secret'],
    'orka-api-scm-egress-proxy-auth': ['token'],
    'orka-api-agent-execution-snapshot': [],
    'orka-api-webhook-tls': [],
}


def compile_plan(objects):
    seen = set()
    claims = set()
    commands = set()
    plan = []
    for obj in objects:
        kind, name = obj['kind'], obj['metadata']['name']
        if kind == 'Secret':
            fields = obj.pop('stringData', {})
            if name in seen or obj.get('data') or sorted(fields) != FIELDS[name]:
                raise ValueError('unexpected secret fields')
            if any(not isinstance(v, str) or len(v) != 64 for v in fields.values()):
                raise ValueError('unexpected field length')
            seen.add(name)
        elif kind == 'PersistentVolumeClaim':
            claims.add(name)
            continue
        elif kind == 'Deployment':
            commands.add(name)
            if any(x in json.dumps(obj) for x in ('/orka-admission', '/provider-auth-proxy',
                                                    '/compat-router', '/orka-host-agent')):
                raise ValueError('profile requires extra roles')
        plan.append(obj)
    if seen != set(FIELDS) or claims != {'orka-api-store', 'orka-api-workspace-publisher'}:
        raise ValueError('profile does not match the guest')
    if commands != {name for ns, name in ROLLOUTS if ns == NS} or len(plan) != 93:
        raise ValueError('deployment profile changed')
    return plan


def hydrate(plan):
    import secrets
    import string
    alphabet = string.ascii_letters + string.digits
    for obj in plan:
        if obj['kind'] in ('ServiceAccount', 'Secret', 'Service', 'Deployment', 'NetworkPolicy', 'Role', 'RoleBinding'):
            obj['metadata'].setdefault('namespace', NS)
        if obj['kind'] == 'Secret':
            if 'stringData' in obj or obj.get('data'):
                raise ValueError('template contains materialized secrets')
            fields = FIELDS[obj['metadata']['name']]
            if fields:
                obj['stringData'] = {key: ''.join(secrets.choice(alphabet) for _ in range(64)) for key in fields}
    return dict(apiVersion='v1', kind='List', items=plan)


def install_plan():
    plan = json.loads((ROOT / 'install.json').read_bytes())
    payload = json.dumps(hydrate(plan)).encode()
    result = subprocess.run([K3S, 'kubectl', 'create', '-f', '-'], input=payload,
                            env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=100)
    if result.returncode:
        for reason in ('namespace', 'invalid', 'alreadyexists', 'notfound', 'forbidden', 'failed', 'refused', 'unknown',
                       'policy', 'permissions', 'admission', 'certificate', 'conflict', 'validation'):
            if reason.encode() in result.stderr.lower():
                mark('install-error-' + reason)
        raise ValueError('local profile install failed')


def images_live(rows):
    raw = run(K3S, 'crictl', 'images', '-o', 'json', check=False, timeout=5)
    images = json.loads(raw or b'{}').get('images', [])
    pairs = {(ref, item['id']) for item in images for ref in item.get('repoDigests', [])}
    return all((r['reference'], r['config']) in pairs for r in rows)


def resources_live(current, objects, active):
    if not active:
        return False
    kinds = {}
    for item in objects:
        meta = item['metadata']
        if meta.get('deletionTimestamp'):
            continue
        kinds.setdefault(item['kind'], {})[(meta.get('namespace'), meta['name'])] = item
    nodes = kinds.get('Node', {})
    if set(nodes) != {(None, 'bridge-lab')}:
        return False
    node = nodes[None, 'bridge-lab'].get('status', {})
    if node.get('nodeInfo', {}).get('bootID') != current or not any(
            c['type'] == 'Ready' and c['status'] == 'True' for c in node.get('conditions', [])):
        return False
    claims = {name: item for (ns, name), item in kinds.get('PersistentVolumeClaim', {}).items() if ns == NS}
    if set(claims) != {'orka-api-store', 'orka-api-workspace-publisher'} or not all(
            item.get('status', {}).get('phase') == 'Bound' for item in claims.values()):
        return False
    for namespace, prefix in ROLLOUTS:
        deploy = kinds.get('Deployment', {}).get((namespace, prefix))
        if not deploy:
            return False
        status = deploy.get('status', {})
        expected = deploy['spec'].get('replicas', 1)
        if (expected < 1 or status.get('observedGeneration') != deploy['metadata']['generation'] or
                any(status.get(k) != expected for k in ('replicas', 'updatedReplicas', 'readyReplicas', 'availableReplicas'))):
            return False
        pods = [pod for (ns, name), pod in kinds.get('Pod', {}).items()
                if ns == namespace and name.startswith(prefix + '-')]
        if len(pods) != expected:
            return False
        for pod in pods:
            state = pod.get('status', {})
            containers = state.get('containerStatuses', [])
            if (state.get('phase') != 'Running' or not containers or
                    len(containers) != len(pod['spec']['containers']) or
                    not any(c['type'] == 'Ready' and c['status'] == 'True' for c in state.get('conditions', []))):
                return False
            if not all(c['ready'] and c.get('containerID', '').removeprefix('containerd://') in active
                       for c in containers):
                return False
    return True


def live_round(pool, current, rows):
    probes = [
        pool.submit(kube, 'get', 'nodes,deployments,pods,persistentvolumeclaims', '-A', '-o', 'json'),
        pool.submit(run, K3S, 'crictl', 'ps', '-o', 'json', check=False, timeout=5),
        pool.submit(images_live, rows),
        pool.submit(kube, 'get', '--raw=/readyz'),
        pool.submit(orka_ready),
    ]
    objects, containers, images, ready, api = [f.result() for f in probes]
    active = {c['id'] for c in json.loads(containers or b'{}').get('containers', []) if c['state'] == 'CONTAINER_RUNNING'}
    return images and ready.strip() == b'ok' and api and resources_live(
        current, json.loads(objects or b'{}').get('items', []), active)


def verify_restart(rows):
    current = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    required = [*rows, json.loads((ROOT / 'dns-id.json').read_bytes())]
    with ThreadPoolExecutor(max_workers=5) as pool:
        wait('live-checks-passed', lambda: live_round(pool, current, required), 80)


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
        mode, streaming = stage_mode(disk, service_bytes, total_bytes)
    rows = selection(rows, mode)
    prepared = DATA / 'lab-installed'
    restarting = mode == 'full' and not streaming and prepared.is_file() and prepared.read_bytes() == b'prebind-v1'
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
        for archive in ('system.tar', 'dns.tar'):
            shutil.copyfile(ROOT / archive, images / archive)
    options = ['--kube-controller-manager-arg=pvclaimbinder-sync-period=1s']
    run('systemd-run', '--unit=bridge-k3s-lab', '--property=Delegate=yes', '--property=StandardOutput=null',
        '--property=StandardError=null', K3S, 'server', '--node-name=bridge-lab', '--data-dir', str(DATA),
        '--write-kubeconfig', CONFIG, '--write-kubeconfig-mode=0600', '--node-ip=192.0.2.2',
        '--bind-address=192.0.2.2', '--advertise-address=192.0.2.2', '--flannel-iface=lab0',
        '--kube-proxy-arg=iptables-min-sync-period=0s', '--disable-cloud-controller',
        '--kube-controller-manager-arg=concurrent-deployment-syncs=8',
        '--flannel-backend=host-gw', '--disable=traefik,servicelb,metrics-server,local-storage,coredns', '--disable-helm-controller', *options)
    mark('server-started')

    def ready():
        return Path('/run/k3s/containerd/containerd.sock').exists() and run(
            K3S, 'crictl', 'info', check=False, timeout=4)

    def provision():
        wait('kube-api', lambda: kube('get', '--raw=/readyz').strip() == b'ok', 60)
        if restarting:
            return
        run(K3S, 'kubectl', 'create', '-f', str(ROOT / 'dns.json'))
        mark('dns-created')
        prepare_storage()

    def install():
        storage.result()
        mark('install-start')
        install_plan()
        mark('installed')

    transfer = Path('/dev/virtio-ports/ai.orka.bridge.transfer')
    if streaming and mode == 'full' and LAB_PORT.is_char_device():
        transfer = LAB_PORT
    with ThreadPoolExecutor(max_workers=4) as pool, (
            transfer.open('r+b', buffering=0) if streaming else nullcontext()) as channel:
        runtime = pool.submit(wait, 'runtime', ready, 20)
        storage = pool.submit(provision)
        if restarting:
            runtime.result()
            storage.result()
            verify_restart(rows)
            return
        services = imports(pool, channel, rows, 'service', streaming, runtime)
        install()
        check_image(json.loads((ROOT / 'dns-id.json').read_bytes()))
        wait('node-ready', nodes_ready, 60)
        for job in services:
            job.result()
        if mode in ('general', 'ai'):
            verify()
            mark('service-ready')
            if channel.write(b'R') != 1:
                raise ConnectionError('service signal failed')
        if mode != 'service':
            for job in imports(pool, channel, rows, 'worker', streaming, runtime):
                job.result()
        verify()
        if mode == 'full' and (not streaming or transfer == LAB_PORT):
            if streaming:
                channel.close()
            prepared.write_bytes(b'prebind-v1')
            if LAB_PORT.is_char_device():
                run('systemd-run', '--unit=bridge-lab-check', '--property=StandardOutput=null',
                    '--property=StandardError=null', '/usr/bin/python3', str(Path(__file__).resolve()), 'check-lab')
        mark('ready-' + mode)


if __name__ == '__main__':
    try:
        if sys.argv[1:] == ['check-lab']:
            serve_health()
        else:
            main()
    except Exception as e:
        mark(type(e).__name__)
        raise SystemExit(1)
