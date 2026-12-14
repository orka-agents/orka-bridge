"""Receive two pinned components on the disposable guest's read-only staging drive."""
import hashlib
import mmap
import os


def receive_part(channel, row, target, binary=False):
    if channel.write(b'D') != 1 or channel.read(1) != b'A':
        raise ConnectionError('stage transfer failed')
    size = row['bytes']
    digest = hashlib.sha256()
    handle = os.open('/dev/vdc', os.O_RDONLY | os.O_DIRECT)
    with os.fdopen(handle, 'rb', buffering=0) as disk, mmap.mmap(-1, 1 << 20) as block, target.open('xb') as dst:
        disk.seek(row['offset'])
        while size:
            count = min(size, len(block))
            padded = (count + 511) // 512 * 512
            n = os.readv(handle, [memoryview(block)[:padded]])
            if n != padded:
                raise ValueError('incomplete part')
            digest.update(block[:count])
            dst.write(block[:count])
            size -= count
    if digest.hexdigest() != row['sha256']:
        raise ValueError('staged part mismatch')
    if binary:
        target.chmod(0o755)
