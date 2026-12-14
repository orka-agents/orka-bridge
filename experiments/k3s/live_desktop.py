"""Single-owner desktop session for the Apple silicon k3s guest."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import uuid

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import macos
import snapshot
from desktop import report
from live_guest import send, receive
from prepare import checked
from progressive import Progressive
from progress_run import verified_item


def emit(**event):
    print('agent ' + json.dumps(event, separators=(',', ':')), flush=True)


def local(prompt):
    result = subprocess.run([HERE / 'LocalModel'], input=prompt.encode(), capture_output=True, timeout=55)
    if result.returncode or not 0 < len(result.stdout) <= 16384:
        raise ValueError('local')
    return result.stdout.decode()


def perform(channel, model, prompt):
    if not prompt.strip() or len(prompt.encode()) > 2048:
        emit(event='error', reason='input')
        return
    sent = time.monotonic()
    send(channel, dict(op='run', prompt=prompt, model=model))
    data = receive(channel)
    ms, answer, failed = 0, None, False
    if data.get('op') == 'infer':
        if data.get('model') != model or data.get('digest') != hashlib.sha256(prompt.encode()).hexdigest():
            raise ValueError('wrong request')
        started = time.monotonic()
        emit(event='inference')
        try:
            if model == 'apple-local':
                answer = local(prompt)
            else:
                emit(event='copilot')
                if not select.select([sys.stdin], [], [], 55)[0]:
                    raise TimeoutError
                answer = json.loads(sys.stdin.readline(100000))['answer']
        except (ValueError, OSError, TimeoutError, subprocess.TimeoutExpired):
            answer = ''
        failed = not answer
        ms = round(1000 * (time.monotonic() - started))
        send(channel, dict(answer=answer))
        data = receive(channel)
    if data.get('op') != 'done' or not answer or data.get('answer') != answer or data.get('model') != model:
        emit(event='error', reason='model' if failed else 'task')
        return
    result(data, 'done', ms, round(1000 * (time.monotonic() - sent)))


def result(data, event, ms=0, total=0):
    proof = data['receipt']
    if not verified_item(proof):
        raise ValueError('unverified')
    emit(event=event, answer=data['answer'], prompt=data['prompt'], task=data['task'], agent=data['agent'],
         uid=proof['task'], job=proof['job'], pod=proof['pod'], image=proof['worker']['image'],
         model=data['model'], model_ms=ms, task_ms=total)


def hold(supervisor, verify, start, first, root, record):
    signal.alarm(0)
    verify.settimeout(145)
    sequence = 1
    with verify.makefile('rwb', buffering=0) as channel:
        send(channel, dict(op='history'))
        history = receive(channel)
        if history.get('op') != 'history':
            raise ValueError('unverified workspace')
        if history['last']:
            result(history['last'], 'history')
        if first:
            tmp = root / 'identity.new'
            tmp.write_text(json.dumps(record))
            tmp.replace(root / 'identity.json')
        emit(event='workspace', resumed=not first)
        report('ready', time.monotonic() - start)
        for line in sys.stdin:
            if line == 'quit\n':
                return sequence
            if line in ('check\n', 'wake\n'):
                if line == 'wake\n':
                    macos.supervisor_call(supervisor, b'P', sequence)
                    time.sleep(1)
                began = time.monotonic()
                if line == 'wake\n':
                    macos.supervisor_call(supervisor, b'R', sequence + 1)
                    sequence += 2
                send(channel, dict(op='check'))
                snapshot.check_live(verify)
                report('woke' if line == 'wake\n' else 'checked', time.monotonic() - began)
            else:
                cmd = json.loads(line)
                perform(channel, cmd['model'], cmd['prompt'])
    return sequence


def expired(*args):
    raise TimeoutError('startup deadline')


def run(root, profile_pin):
    start = time.monotonic()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError('unsafe guest directory')
    with os.fdopen(os.open(root / 'session.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), 'r+b') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            report('busy')
            raise
        record_path = root / 'identity.json'
        first = not record_path.exists()
        profile = json.loads(checked(HERE / 'progress.json', profile_pin).read_bytes())
        if first:
            ident = str(uuid.uuid4())
        else:
            record = json.loads(record_path.read_bytes())
            ident = str(uuid.UUID(record['id']))
            if record['profile'] != profile_pin:
                raise ValueError('preserve previous workspace')
        home = root / ident
        if first:
            home.mkdir(mode=0o700)
        if home.is_symlink() or not home.is_dir() or any(f.is_symlink() for f in home.iterdir()):
            raise ValueError('unexpected workspace files')
        exe = HERE / 'BridgeLabVM'
        report('restoring')
        pipeline = None
        with ThreadPoolExecutor(max_workers=1) as pool, tempfile.TemporaryDirectory(dir=root) as temp:
            if first:
                args = SimpleNamespace(base=HERE / 'proof.spz', service=HERE / 'service.raw',
                                       worker=HERE / 'worker.raw', lazy=None, rate_mbps=None)
                pipeline = Progressive(Path(temp), args, pool, start, profile)
                pipeline.stage = home / 'stage.raw'
                pipeline.begin('full')
                macos.restore(args.base, home / 'os.raw', profile['base'])
                macos.extract_boot(home / 'os.raw', home)
                config = macos.setup(exe, home, 3)
                record = dict(id=ident, profile=profile_pin, machine=config['machineId'], mac=config['mac'])
            else:
                config = dict(version=1, memoryBytes=3 << 30, installationPath=str(home),
                              osDiskPath=str(home / 'os.raw'), stateDiskPath=str(home / 'state.raw'),
                              machineId=record['machine'], mac=record['mac'])
                with (home / 'stage.raw').open('r+b') as stage:
                    stage.seek(-512, 2)
                    stage.write(b'bridge-lab-prebind-v1'.ljust(512, b'\0'))
                    stage.flush()
                    os.fsync(stage.fileno())

            def connected(supervisor, channel):
                return hold(supervisor, channel, start, first, root, record)

            signal.signal(signal.SIGALRM, expired)
            signal.alarm(125)
            macos.session(exe, home, ident, config, first, {}, False, pipeline, hold=connected,
                          progress=report, restart=not first)


if __name__ == '__main__':
    os.umask(0o077)
    try:
        run(Path(sys.argv[1]), sys.argv[2])
    except TimeoutError:
        report('timeout')
        raise SystemExit(1)
    except BlockingIOError:
        raise SystemExit(1)
    except Exception:
        report('failed')
        raise SystemExit(1)
