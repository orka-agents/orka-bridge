"""Launch the disposable lab while its separately verified k3s and DNS payloads arrive."""
from compression import zstd
import hashlib
import os
import re
import time

from delivery import ARCHIVES, Pipeline, download
from prepare import checked


PARTS = {
    'k3s.zst': (71106722, '089e966dccae8165de3903b19e794b6fa64e5a23a8d9c891d2ad871c7d0daf09'),
    'dns.tar': (10506240, '861ea2d83f16ea15b1d88075baddcf1df9eed3fcda025498168c2085f6bb3e89'),
}


def decode(data, row, compressed):
    if len(data) != row['length']:
        raise ValueError('part length')
    if compressed:
        decoder = zstd.ZstdDecompressor()
        data = decoder.decompress(data, row['bytes'] + 1)
        if not decoder.eof or decoder.unused_data:
            raise ValueError('invalid compressed frame')
    if len(data) != row['bytes'] or hashlib.sha256(data).hexdigest() != row['sha256']:
        raise ValueError('bad decoded part')
    return data


def aligned(n):
    return ((n + 4095) // 4096) * 4096


class Progressive(Pipeline):
    def __init__(self, root, args, pool, start, profile):
        super().__init__(root, args, pool, start)
        self.plan = profile['parts']
        expected = profile['archives']
        if set(expected) != set(ARCHIVES):
            raise ValueError('archive set mismatch')
        self.pending = []
        self.size = 0
        for path, names in ((args.service, ('controller', 'publisher')), (args.worker, tuple(ARCHIVES)[2:])):
            offset = 0
            for name in names:
                length, pin = expected[name]
                if name != 'ai-worker' and (length, pin) != ARCHIVES[name]:
                    raise ValueError('unexpected archive change')
                if not re.fullmatch('[a-f0-9]{64}', pin):
                    raise ValueError('invalid archive digest')
                if type(length) is not int or not 0 < length <= 90 << 20 or length % 512:
                    raise ValueError('invalid archive geometry')
                self.pending.append((path, root / (name + '.tar'), offset, length, pin))
                offset += length
            if path.stat().st_size != offset:
                raise ValueError('wrong archive size')
            self.size += offset
        self.root = root
        self.inputs = args.base.parent
        self.clock = {}

    def send_part(self, name):
        row = self.plan[name]
        source = self.inputs / name
        if self.rate:
            source = download(source, self.root / name, self.rate, 0, row['length'], row['digest'])
        else:
            checked(source, row['digest'])
        raw = decode(source.read_bytes(), row, name == 'k3s.zst')
        with self.stage.open('r+b') as disk:
            disk.seek(row['offset'])
            disk.write(raw)
            disk.flush()
            os.fsync(disk.fileno())
        self.clock[name] = round(time.monotonic() - self.start, 3)
        return row['length']

    def begin(self, mode):
        size = self.size
        if mode != 'full':
            raise ValueError('requires full guest')
        if not isinstance(self.plan, dict) or (self.plan and set(self.plan) != set(PARTS)):
            raise ValueError('unexpected guest parts')
        parts = tuple(PARTS) if self.plan else ()
        for name in parts:
            row = self.plan[name]
            if (row['bytes'], row['sha256']) != PARTS[name] or not 0 < row['length'] <= 80 << 20:
                raise ValueError('invalid guest part')
            if (self.inputs / name).stat().st_size != row['length'] or row['offset'] != size:
                raise ValueError('bad stage layout')
            size += aligned(self.plan[name]['bytes'])
        with self.stage.open('xb') as stage:
            stage.seek(size)
            stage.write(b'bridge-stream-full'.ljust(512, b'\0'))
        self.jobs = [self.pool.submit(self.send_part, n) for n in parts]
        self.jobs += [self.pool.submit(self.load, row) for row in self.pending]
