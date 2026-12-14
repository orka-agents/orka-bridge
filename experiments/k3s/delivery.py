"""Measure private, rate-limited HTTP range transfers with no listening socket."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
import os
import re
import socket
import time

from prepare import checked


def send_range(connection, path, rate):
    class Transfer(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            request = re.fullmatch('bytes=([0-9]+)-([0-9]+)', self.headers.get('Range', ''))
            size = path.stat().st_size
            if self.path != '/artifact' or request is None:
                self.send_error(400)
                return
            start, end = map(int, request.groups())
            if not 0 <= start <= end < size:
                self.send_error(416)
                return
            self.send_response(206)
            self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
            self.send_header('Content-Length', str(end - start + 1))
            self.end_headers()
            with path.open('rb') as source:
                source.seek(start)
                sent = 0
                begin = time.monotonic()
                while sent <= end - start:
                    block = source.read(min(128 << 10, end - start + 1 - sent))
                    if not block:
                        raise ValueError('file truncated')
                    sent += len(block)
                    time.sleep(max(0, begin + sent * 8 / (rate * 1_000_000) - time.monotonic()))
                    self.wfile.write(block)

    with connection:
        Transfer(connection, ('local', 0), None)


def download(path, dest, rate, offset, length, pin):
    end = offset + length - 1
    if offset < 0 or length <= 0 or not 1 <= rate <= 10000:
        raise ValueError('invalid range or rate')
    digest = hashlib.sha256()
    client, server = socket.socketpair()
    with ThreadPoolExecutor(max_workers=1) as executor, client:
        request = executor.submit(send_range, server, path, rate)
        client.settimeout(30)
        http = HTTPConnection('local')
        http.sock = client
        try:
            http.request('GET', '/artifact', headers={'Range': f'bytes={offset}-{end}'})
            with http.getresponse() as reply, dest.open('xb') as out:
                if (reply.status != 206 or reply.length != length or
                        reply.getheader('Content-Range') != f'bytes {offset}-{end}/{path.stat().st_size}'):
                    raise ValueError('invalid HTTP range')
                while chunk := reply.read(256 << 10):
                    digest.update(chunk)
                    out.write(chunk)
                if out.tell() != length or digest.hexdigest() != pin:
                    raise ValueError('invalid HTTP payload')
        finally:
            http.close()
        request.result()
    return dest


def artifact(path, root, name, rate, pin):
    if rate:
        return download(path, root / name, rate, 0, path.stat().st_size, pin)
    return checked(path, pin)


ARCHIVES = {
    'controller': (61388800, '4d3e18487cae964ba1ecb017884bd891a36c01c1407436b85d1a6ba519a652f1'),
    'publisher': (36638720, 'ee3cd76a8dbb8672007f3a15a16b35f17b9128ef02ee23fb2d0a32e2055b6aea'),
    'ai-worker': (76267520, '4c178a25a5fe48567cfe7528b1b4bc92ecb30df040e11e04fe29c92ff589e5c5'),
    'general-worker': (15073280, 'b213bc0d89ca2db6b34043e582e01570e212df4642045e8473b87fb0c6464550'),
    'session-loader': (1914880, 'fbe7901f2ec65598ddb78d386ea020e4422bb699b129a3357d176e5ea82480df'),
    'vekil': (6543360, 'ed5bcbaaf7572e9250e3e77b506ef1cbf56169b46960a518a06c807aca64cb4e'),
    'model-launcher': (911360, '19d43a387bb45d56b1375a2283a269046d4b6a6cd5ec1a74f1b2ce7f20fde9f3'),
}


def ranges(service, worker, lazy):
    if lazy and (not worker or lazy not in ('ai', 'general')):
        raise ValueError('invalid worker selection')
    for path, keys in [(service, ('controller', 'publisher')), (worker, tuple(ARCHIVES)[2:])]:
        if not path:
            continue
        offset = 0
        for name in keys:
            length, pin = ARCHIVES[name]
            if not lazy or not name.endswith('-worker') or name == lazy + '-worker':
                yield path, name, offset, length, pin
            offset += length


def local_slice(path, target, start, size, pin):
    with path.open('rb') as source, target.open('xb') as out:
        source.seek(start)
        while size:
            block = source.read(min(size, 1 << 20))
            if not block:
                raise ValueError('truncated local archive')
            out.write(block)
            size -= len(block)
    return checked(target, pin)


class Pipeline:
    def __init__(self, root, args, pool, start):
        self.start = start
        self.pool = pool
        self.rate = args.rate_mbps
        self.total = args.base.stat().st_size
        self.stage = root / 'stage.raw'
        self.pending = []
        self.deferred = []
        for path, name, offset, length, pin in ranges(args.service, args.worker, args.lazy):
            row = (path, root / (name + '.tar'), offset, length, pin)
            if args.lazy and name not in ('controller', 'publisher'):
                self.deferred.append(row)
            else:
                self.pending.append(row)

    def load(self, row):
        path, target, offset, length, pin = row
        if self.rate:
            download(path, target, self.rate, offset, length, pin)
        else:
            local_slice(path, target, offset, length, pin)
        start = offset
        if target.stem not in ('controller', 'publisher'):
            start += ARCHIVES['controller'][0] + ARCHIVES['publisher'][0]
        with target.open('rb') as src, self.stage.open('r+b') as disk:
            disk.seek(start)
            while block := src.read(1 << 20):
                disk.write(block)
            disk.flush()
            os.fsync(disk.fileno())
        return length

    def begin(self, mode):
        with self.stage.open('xb') as stage:
            stage.seek(sum(size for size, pin in ARCHIVES.values()))
            stage.write(('bridge-stream-' + mode).encode().ljust(512, b'\0'))
        self.jobs = [self.pool.submit(self.load, row) for row in self.pending]

    def transfer(self, channel):
        channel.settimeout(150)
        try:
            self.deliver(channel)
            if self.deferred:
                if channel.recv(1) != b'R':
                    raise RuntimeError('service gate missing')
                print('service ready seconds', round(time.monotonic() - self.start, 3), 'bytes', self.total, flush=True)
                self.jobs = [self.pool.submit(self.load, row) for row in self.deferred]
                self.deliver(channel)
        finally:
            for job in self.jobs:
                job.cancel()

    def deliver(self, channel):
        for task in self.jobs:
            if channel.recv(1) != b'D':
                raise RuntimeError('expected guest archive request')
            self.total += task.result()
            channel.sendall(b'A')
