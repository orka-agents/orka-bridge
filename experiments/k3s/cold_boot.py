"""Throwaway ARM64 guest benchmark. No Bridge readiness journal or model operations."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = Path('/opt/bridge/k3s-lab')
K3S = str(ROOT / 'k3s')
DATA = Path('/var/lib/bridge/k3s-lab')
CONFIG = '/run/bridge-k3s.yaml'
LOG = Path('/var/log/bridge-lab-times')
NS = 'orka-system'
ENV = dict(PATH='/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin', HOME='/root', KUBECONFIG=CONFIG, K3S_DATA_DIR=str(DATA),
           CRI_CONFIG_FILE=str(DATA / "agent/etc/crictl.yaml"), CONTAINER_RUNTIME_ENDPOINT="unix:///run/k3s/containerd/containerd.sock")
ROWS = json.loads((ROOT / 'images.json').read_bytes())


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


def fetch(stage):
    paths = []
    with open('/dev/vdc', 'rb') as stream:
        for row in ROWS:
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
    def exact():
        raw = run(K3S, 'crictl', 'inspecti', '-o', 'json', row['reference'], check=False)
        if not raw:
            return False
        status = json.loads(raw)['status']
        return status['id'] == row['config'] and row['reference'] in status['repoDigests']
    wait(row['name'], exact, 15)
    path.unlink()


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
        return claims and all(c.get('status', {}).get('phase') == 'Bound' for c in claims)
    wait('volumes', bound, 55)
    for ns, name in [('kube-system','coredns'), (NS,'orka-api-controller'),
                     (NS,'orka-api-workspace-publisher'), (NS,'orka-api-scm-egress-proxy')]:
        run(K3S, 'kubectl', '-n', ns, 'rollout', 'status', 'deployment/' + name, '--timeout=60s', timeout=70)
        mark('rollout-' + name)
    wait('orka-api-ready', orka_ready)
    if kube('get', '--raw=/readyz').strip() != b'ok' or not nodes_ready() or not bound():
        raise ValueError('cluster unhealthy')


def main():
    os.umask(0o077)
    if Path('/sys/block/vdc/serial').read_text().strip() != 'bridge-staging':
        raise ValueError('requires the laboratory stage disk')
    if Path('/var/lib/bridge/bootstrap.json').exists() or not os.path.ismount('/var/lib/bridge'):
        raise ValueError('requires fresh disposable state')
    service_bytes = sum(r['bytes'] for r in ROWS if r['stage'] == 'service')
    total_bytes = sum(r['bytes'] for r in ROWS)
    with open('/dev/vdc', 'rb') as disk:
        size = disk.seek(0, os.SEEK_END)
    if size not in (service_bytes, total_bytes):
        raise ValueError('unexpected stage disk length')
    DATA.mkdir(mode=0o700)
    mark('begin')
    run('ip', 'link', 'add', 'lab0', 'type', 'dummy')
    run('ip', 'addr', 'add', '192.0.2.2/24', 'dev', 'lab0')
    run('ip', 'link', 'set', 'lab0', 'up')
    run('ip', 'route', 'add', 'default', 'dev', 'lab0', 'metric', '1')
    images = DATA / 'agent/images'
    images.mkdir(parents=True)
    shutil.copyfile(ROOT / 'system.tar', images / 'system.tar')
    run('systemd-run', '--unit=bridge-k3s-lab', '--property=Delegate=yes', '--property=StandardOutput=null',
        '--property=StandardError=null', K3S, 'server', '--node-name=bridge-lab', '--data-dir', str(DATA),
        '--write-kubeconfig', CONFIG, '--write-kubeconfig-mode=0600', '--node-ip=192.0.2.2',
        '--bind-address=192.0.2.2', '--advertise-address=192.0.2.2', '--flannel-iface=lab0',
        '--flannel-backend=host-gw', '--disable=traefik,servicelb,metrics-server', '--disable-helm-controller')
    mark('server-started')
    services = fetch('service')
    wait('runtime', lambda: Path('/run/k3s/containerd/containerd.sock').exists() and
         run(K3S,'crictl','info',check=False,timeout=4), 15)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(import_one, item) for item in services]
        wait('kube-api', lambda: kube('get', '--raw=/readyz').strip() == b'ok', 60)
        wait('node-ready', nodes_ready, 60)
        for j in jobs:
            j.result()
        mark('install-start')
        run('helm', 'install', 'orka', str(ROOT / 'chart.tgz'), '--create-namespace', '-n', NS,
            '--kubeconfig', CONFIG, '-f', str(ROOT / 'values.json'), timeout=100)
        mark('installed')
        jobs = []
        if size == total_bytes:
            jobs = [pool.submit(import_one, item) for item in fetch('worker')]
        verify()
        for j in jobs:
            j.result()
        mark('all-images-and-orka-ready' if size == total_bytes else 'service-only')


if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        mark(type(e).__name__)
        raise SystemExit(1)
