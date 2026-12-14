"""Fixed offline Task probe for a disposable k3s qualification VM."""
import json
from pathlib import Path
import re
import struct
import subprocess
import time
import uuid

NS = 'orka-system'
API = 'core.orka.ai/v1alpha1'
K3S = '/opt/bridge/k3s-lab/k3s'
NAME = 'bridge-check'
RESOURCE = 'tasks.core.orka.ai'


def require(ok, code):
    if not ok:
        raise ValueError(code)


def owned(objs, uid):
    return [obj for obj in objs if any(ref.get('controller') is True and ref.get('uid') == uid
            for ref in obj['metadata'].get('ownerReferences', []))]


def evidence(task, uid, jobs, pods, image, required=None):
    require(task['metadata']['uid'] == uid and task['status']['phase'] == 'Succeeded', 'task')
    jobs = owned(jobs, uid)
    require(len(jobs) == 1, 'job-owner')
    job = jobs[0]
    require(job['status'].get('succeeded') == 1, 'job-result')
    job_uid = job['metadata']['uid']
    require(task['status'].get('jobUID', job_uid) == job_uid, 'job-uid')
    pods = owned(pods, job_uid)
    require(len(pods) == 1, 'pod-owner')
    pod = pods[0]
    require(pod['status']['phase'] == 'Succeeded', 'pod-result')
    workers = pod['status']['containerStatuses']
    require(len(workers) == 1, 'worker-count')

    def verified(status, row):
        ended = status['state']['terminated']
        require(ended.get('exitCode') == 0, 'exit-code')
        digest = status['imageID'].split('@')[-1].removeprefix('containerd://')
        require(digest == row['reference'].split('@')[-1], 'image')
        require(re.fullmatch(r'sha256:[a-f0-9]{64}', digest), 'digest')
        return dict(image=digest, exit=0)

    init = {r['name']: r for r in pod['status'].get('initContainerStatuses', [])}
    require(len({uid, job_uid, pod['metadata']['uid']}) == 3, 'uid')
    return dict(task=str(uuid.UUID(uid)), job=str(uuid.UUID(job_uid)), pod=str(uuid.UUID(pod['metadata']['uid'])),
                task_owner_verified=True, job_owner_verified=True,
                phase='Succeeded', worker=verified(workers[0], image),
                init={name: verified(init[name], ref) for name, ref in (required or {}).items()})


class Proof:
    def __init__(self, env, rows, channel):
        self.channel = channel
        self.env = env
        self.images = {r['name']: r for r in rows}
        self.stage = 'preflight'
        self.phase = 'Unknown'
        self.times = {}

    def request(self, *args, data=None):
        p = subprocess.run([K3S, 'kubectl', '--request-timeout=6s', *args, '-o', 'json'],
                           env=self.env, input=json.dumps(data).encode() if data else b'',
                           capture_output=True, timeout=10)
        if p.returncode:
            for key in ('Forbidden', 'NotFound', 'Invalid', 'AlreadyExists', 'BadRequest', 'InternalError'):
                if ('(' + key + ')').encode() in p.stderr:
                    raise ValueError(key)
            raise ValueError('request')
        require(len(p.stdout) <= 4 << 20, 'oversize')
        return json.loads(p.stdout)

    def create(self, obj):
        return self.request('create', '-f', '-', data=obj)

    def get(self, resource, ns=NS):
        return self.request('-n', ns, 'get', resource)

    def submit(self, name, spec, role, required=None):
        self.phase = 'Unknown'
        self.stage = 'create-' + name
        obj = dict(apiVersion=API, kind='Task', metadata=dict(name=name, namespace=NS), spec=spec)
        start = time.monotonic()
        uid = self.create(obj)['metadata']['uid']
        require(obj['spec']['type'] == 'container', 'kind')
        self.times['accepted'] = round(time.monotonic() - start, 3)
        self.stage = 'poll-' + name
        while time.monotonic() - start < 115:
            task = self.get(RESOURCE + '/' + name)
            require(task['metadata']['uid'] == uid, 'replaced')
            phase = task.get('status', {}).get('phase')
            if phase in ('Pending', 'Running', 'Succeeded', 'Failed', 'Cancelled', 'AwaitingApproval'):
                self.phase = phase
            if phase == 'Succeeded':
                break
            require(phase not in ('Failed', 'Cancelled'), 'task-failed')
            time.sleep(.25)
        else:
            raise ValueError('deadline')
        self.times['succeeded'] = round(time.monotonic() - start, 3)
        require(self.channel.write(b'S') == 1, 'notify')
        self.stage = 'verify-' + name
        jobs = self.get('jobs')['items']
        pods = self.get('pods')['items']
        proof = evidence(task, uid, jobs, pods, self.images[role], required)
        pod = next(p for p in pods if p['metadata']['uid'] == proof['pod'])
        container, = pod['spec']['containers']
        require(container.get('command') == spec['command'] and container['image'] == spec['image'], 'command')
        self.times['verified'] = round(time.monotonic() - start, 3)
        return dict(name=name, **proof, times=dict(self.times))

    def compute(self):
        ref = self.images['session-loader']['reference']
        spec = dict(type='container', image=ref, timeout='90s', retryPolicy=dict(maxRetries=0),
                    command=['sh', '-ec', 'n=0; i=1; while [ "$i" -le 100 ]; do n=$((n + i)); i=$((i + 1)); done; test "$n" -eq 5050; echo "$n"'])
        return self.submit(NAME, spec, 'session-loader')

    def run(self):
        require(Path('/sys/block/vdc/serial').read_text().strip() == 'bridge-staging', 'staging')
        require(not Path('/var/lib/bridge/bootstrap.json').exists() and
                Path('/var/lib/bridge/k3s-lab/lab-installed').is_file(), 'disposable')
        return [self.compute()]


def report(channel, env, rows):
    probe = Proof(env, rows, channel)
    require(channel.read(1) == b'T', 'handshake')
    try:
        result = dict(checks=probe.run())
    except Exception as error:
        if 'succeeded' not in probe.times:
            require(channel.write(b'E') == 1, 'failure')
        reason = str(error) if type(error) is ValueError and re.fullmatch('[a-zA-Z-]{1,32}', str(error)) else type(error).__name__
        result = dict(stage=probe.stage, phase=probe.phase, error=reason, times=probe.times)
    data = json.dumps(result, separators=(',', ':')).encode()
    require(len(data) < 8192, 'length')
    require(channel.write(struct.pack('>I', len(data)) + data) == len(data) + 4, 'send')
