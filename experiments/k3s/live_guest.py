"""Serve bounded Orka AI Task operations over the dedicated local VM channel."""
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import struct
import time
import uuid

from task_probe import Proof, evidence, require, API, NS, RESOURCE

ADDRESS = '192.0.2.2'
PORT = 18768
FOLDER = Path('/var/lib/bridge/k3s-lab')
SYSTEM = 'You are a concise assistant in Orka Bridge. Answer the user directly in one short sentence. Do not call tools.'


def send(channel, obj):
    data = json.dumps(obj, ensure_ascii=False).encode()
    require(0 < len(data) <= 65536, 'frame-size')
    pending = memoryview(struct.pack('>I', len(data)) + data)
    while pending:
        written = channel.write(pending)
        if not written:
            raise ConnectionError
        pending = pending[written:]


def exact(channel, count):
    data = bytearray()
    while len(data) < count:
        block = channel.read(count - len(data))
        if not block:
            raise ConnectionError
        data.extend(block)
    return data


def receive(channel):
    length, = struct.unpack('>I', exact(channel, 4))
    require(0 < length <= 65536, 'bad-length')
    return json.loads(exact(channel, length))


def mentions(content, prompt):
    if isinstance(content, str):
        return prompt in content
    return isinstance(content, list) and any(
        isinstance(item, dict) and isinstance(item.get('text'), str) and prompt in item['text']
        for item in content)


class Completion(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        ctx = self.server
        size = int(self.headers.get('Content-Length', '0'))
        if self.path not in ('/v1/chat/completions', '/v1/responses'):
            self.send_error(404)
            return
        if not hmac.compare_digest(self.headers.get('Authorization', ''), 'Bearer ' + ctx.access):
            self.send_error(403)
            return
        if self.path.endswith('/responses'):
            self.send_response(400)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"unsupported_api: does not support /responses","type":"invalid_request_error"}}')
            return
        if not 0 < size <= 1048576 or ctx.asked:
            self.send_error(400)
            return
        payload = json.loads(self.rfile.read(size))
        messages = payload.get('messages', [])
        if (payload.get('model') != ctx.model or not isinstance(messages, list)
                or not any(m.get('role') == 'user' and mentions(m.get('content'), ctx.prompt)
                           for m in messages)):
            ctx.failure = 'input'
            self.send_error(400)
            return
        ctx.asked = True
        send(ctx.channel, dict(op='infer', digest=hashlib.sha256(ctx.prompt.encode()).hexdigest(), model=ctx.model))
        reply = receive(ctx.channel)
        answer = reply.get('answer', '')
        if not answer or len(answer.encode()) > 16384:
            ctx.failure = 'model'
            self.send_error(502)
            return
        ctx.answer = answer
        stream = payload.get('stream') is True
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream' if stream else 'application/json')
        self.end_headers()
        data = dict(id='chatcmpl-' + uuid.uuid4().hex, created=int(time.time()), model=ctx.model)
        msg = dict(role='assistant', content=answer)
        if stream:
            for delta, reason in [(msg, None), ({}, 'stop')]:
                part = dict(data, object='chat.completion.chunk', choices=[dict(index=0, delta=delta, finish_reason=reason)])
                self.wfile.write(b'data: ' + json.dumps(part).encode() + b'\n\n')
            self.wfile.write(b'data: [DONE]\n\n')
        else:
            data.update(object='chat.completion', choices=[dict(index=0, message=msg, finish_reason='stop')])
            self.wfile.write(json.dumps(data).encode())


class Listener(HTTPServer):
    def get_request(self):
        connection, peer = super().get_request()
        connection.settimeout(8)
        return connection, peer

    def handle_error(self, *args):
        self.failure = 'transport'


def resource(kind, name, spec):
    return dict(apiVersion=API, kind=kind, metadata=dict(name=name, namespace=NS), spec=spec)


class Agent(Proof):
    def ensure(self, plural, obj):
        name = obj['metadata']['name']
        try:
            current = self.get(plural + '/' + name)
        except ValueError as exc:
            if str(exc) != 'NotFound':
                raise
            current = self.create(obj)
        for key, value in obj['spec'].items():
            require(current['spec'][key] == value, 'agent-mismatch')
        return current

    def setup(self, model):
        self.stage = 'provider'
        if not hasattr(self, 'access'):
            access = os.urandom(32).hex()
            self.request('apply', '--server-side', '--field-manager=bridge-local', '-f', '-',
                         data=dict(apiVersion='v1', kind='Secret', metadata=dict(namespace=NS, name='bridge-model'),
                                   stringData={'api-key': access}))
            self.access = access
        name = 'bridge-' + hashlib.sha256(model.encode()).hexdigest()[:12]
        self.ensure('providers.core.orka.ai', resource('Provider', name, dict(type='openai',
                    defaultModel=model, baseURL=f'http://{ADDRESS}:{PORT}/v1',
                    secretRef=dict(name='bridge-model', key='api-key'))))
        self.stage = 'agent'
        agent = self.ensure('agents.core.orka.ai', resource('Agent', name, dict(providerRef=dict(name=name),
                            model=dict(name=model), systemPrompt=dict(inline=SYSTEM))))
        return name, agent['metadata']['uid'], self.access

    def execute(self, req):
        self.stage = 'input'
        model, prompt = req['model'], req['prompt']
        require(re.fullmatch('[A-Za-z0-9._-]{1,100}', model), 'invalid-model')
        require(0 < len(prompt.encode()) <= 2048 and prompt.strip(), 'invalid-prompt')
        name, agent, access = self.setup(model)
        self.stage = 'listen'
        with Listener((ADDRESS, PORT), Completion) as listener:
            listener.timeout = .18
            listener.model, listener.access = model, access
            listener.prompt, listener.channel = prompt, self.channel
            listener.answer, listener.failure, listener.asked = None, None, False
            task = 'bridge-run-' + uuid.uuid4().hex[:16]
            self.stage = 'submit'
            spec = dict(type='ai', agentRef=dict(name=name), prompt=prompt, timeout='100s', retryPolicy=dict(maxRetries=0))
            uid = self.create(resource('Task', task, spec))['metadata']['uid']
            self.stage = 'worker'
            started = time.monotonic()
            while time.monotonic() - started < 110:
                listener.handle_request()
                if listener.failure:
                    raise ValueError(listener.failure)
                obj = self.get(RESOURCE + '/' + task)
                require(obj['metadata']['uid'] == uid, 'replaced')
                status = obj.get('status', {})
                phase = status.get('phase')
                if phase == 'Succeeded' and status.get('resultRef', {}).get('available'):
                    break
                if phase in ('Failed', 'Cancelled', 'AwaitingApproval'):
                    self.stage = 'task'
                    raise ValueError('task-failed')
            else:
                raise ValueError('deadline')
            self.stage = 'evidence'
            require(listener.answer, 'no-inference')
            receipt = evidence(obj, uid, self.get('jobs')['items'], self.get('pods')['items'], self.images['ai-worker'])
            require(obj['spec']['agentRef']['name'] == name and obj['spec']['type'] == 'ai', 'wrong-agent')
            return dict(op='done', task=task, answer=listener.answer, agent=agent, receipt=receipt,
                        model=model, prompt=prompt,
                        worker_ms=round((time.monotonic() - started) * 1000))


def serve(channel, env, rows, check):
    os.umask(0o077)
    agent = Agent(env, rows, channel)
    while True:
        req = receive(channel)
        if req.get('op') == 'check':
            check(channel, rows)
            continue
        if req.get('op') == 'history':
            marker = FOLDER / 'last-agent.json'
            last = json.loads(marker.read_bytes()) if marker.is_file() else None
            if last:
                try:
                    obj = agent.get(RESOURCE + '/' + last['task'])
                    owner = agent.get('agents.core.orka.ai/' + obj['spec']['agentRef']['name'])
                    require(obj['metadata']['uid'] == last['receipt']['task'] and obj['status']['phase'] == 'Succeeded'
                            and obj['status']['resultRef']['available'] and owner['metadata']['uid'] == last['agent'],
                            'lost-history')
                except ValueError:
                    last = None
            send(channel, dict(op='history', last=last))
            continue
        require(req.get('op') == 'run', 'bad-request')
        try:
            result = agent.execute(req)
            tmp = FOLDER / 'last-agent.pending'
            tmp.write_text(json.dumps(result))
            tmp.replace(FOLDER / 'last-agent.json')
        except Exception as exc:
            reason = str(exc) if type(exc) is ValueError and re.fullmatch('[A-Za-z-]{1,36}', str(exc)) else 'internal'
            result = dict(op='failed', stage=agent.stage, reason=reason)
        send(channel, result)
