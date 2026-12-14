"""Bounded sparse-Zstandard transport for the disposable 16 GiB ARM64 base."""
import argparse
from compression import zstd
import errno
import hashlib
import os
from pathlib import Path
import struct
import time

SIZE = 16 << 30
CHUNK = 1 << 20
HEADER = struct.Struct('>QI')
MAGIC = b'BRIDGE-LAB-ZSTD-1\n'


def pack(raw, target):
    with raw.open('rb', buffering=0) as src:
        if os.fstat(src.fileno()).st_size != SIZE:
            raise ValueError('unexpected disk geometry')
        with zstd.open(target, 'xb', level=17) as dst:
            dst.write(MAGIC)
            pos = 0
            while pos < SIZE:
                try:
                    pos = os.lseek(src.fileno(), pos, os.SEEK_DATA)
                except OSError as e:
                    if e.errno == errno.ENXIO:
                        break
                    raise
                end = min(os.lseek(src.fileno(), pos, os.SEEK_HOLE), SIZE)
                src.seek(pos)
                while pos < end:
                    block = src.read(min(end - pos, CHUNK))
                    if not block:
                        raise ValueError('source disk changed')
                    dst.write(HEADER.pack(pos, len(block)))
                    dst.write(block)
                    pos += len(block)
            dst.write(HEADER.pack(SIZE, 0))
    with target.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def restore(source, target, expected):
    with source.open('rb') as f:
        if hashlib.file_digest(f, 'sha256').hexdigest() != expected:
            raise ValueError('base artifact hash mismatch')
        f.seek(0)
        with zstd.open(f) as src, target.open('xb') as dst:
            try:
                if src.read(len(MAGIC)) != MAGIC:
                    raise ValueError('unknown base format')
                dst.truncate(SIZE)
                end = 0
                while True:
                    pos, size = HEADER.unpack(src.read(HEADER.size))
                    if (pos, size) == (SIZE, 0):
                        if src.read(1):
                            raise ValueError('extra records')
                        break
                    if pos < end or not 0 < size <= CHUNK or pos + size > SIZE:
                        raise ValueError('invalid disk extent')
                    block = src.read(size)
                    if len(block) != size:
                        raise ValueError('truncated extent')
                    dst.seek(pos)
                    dst.write(block)
                    end = pos + size
                dst.flush()
                os.fsync(dst.fileno())
            except Exception:
                target.unlink(missing_ok=True)
                raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['pack','restore'])
    parser.add_argument('source', type=Path)
    parser.add_argument('target', type=Path)
    parser.add_argument('--sha256')
    args = parser.parse_args()
    os.umask(0o077)
    start = time.monotonic()
    if args.action == 'pack':
        print(pack(args.source, args.target))
    elif args.sha256:
        restore(args.source, args.target, args.sha256)
    else:
        parser.error('restore requires a trusted --sha256')
    print(args.target.stat().st_size, round(time.monotonic()-start,3))
