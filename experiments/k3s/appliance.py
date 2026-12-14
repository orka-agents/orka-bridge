"""Assemble an unbooted direct-kernel ARM64 guest in a disposable Linux builder."""
import argparse
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tarfile
import tempfile

SIZE = 2 << 30
BOOT = SIZE - (64 << 20)
HEADER = struct.Struct('>8sQQ')
MAGIC = b'ORKAVZ03'
KERNEL = '6.12.95+deb12-arm64'


def extract_boot(disk, folder):
    with disk.open('rb') as src:
        if os.fstat(src.fileno()).st_size != SIZE:
            raise ValueError('wrong disk size')
        src.seek(BOOT)
        tag, kernel, ramdisk = HEADER.unpack(src.read(HEADER.size))
        if tag != MAGIC or not kernel or not ramdisk or BOOT + HEADER.size + kernel + ramdisk > SIZE:
            raise ValueError('invalid boot header')
        for name, n in [('kernel', kernel), ('initrd', ramdisk)]:
            data = src.read(n)
            if len(data) != n or (name == 'kernel' and data[56:60] != b'ARMd'):
                raise ValueError('invalid ARM64 boot payload')
            with (folder / name).open('xb') as dst:
                dst.write(data)


def system_images(target):
    with tarfile.open('/opt/bridge/k3s-lab/system.tar', 'r:') as src, tarfile.open(target, 'x:') as dst:
        index = json.load(src.extractfile('index.json'))
        index['manifests'] = [item for item in index['manifests']
                              if '/local-path-provisioner:' not in item['annotations']['io.containerd.image.name']]
        if len(index['manifests']) != 3:
            raise ValueError('unexpected offline image set')
        seen = set()
        def visit(desc):
            key = 'blobs/' + desc['digest'].replace(':', '/')
            if key in seen:
                return
            data = src.extractfile(key).read()
            if len(data) != desc['size'] or desc['digest'] != 'sha256:' + hashlib.sha256(data).hexdigest():
                raise ValueError('system image mismatch')
            seen.add(key)
            dst.addfile(src.getmember(key), src.extractfile(key))
            if desc['mediaType'].endswith('json'):
                obj = json.loads(data)
                for child in obj.get('manifests', []):
                    platform = child.get('platform', {})
                    if platform.get('os') == 'linux' and platform.get('architecture') == 'arm64':
                        visit(child)
                if 'layers' in obj:
                    visit(obj['config'])
                    for layer in obj['layers']:
                        visit(layer)
        for item in index['manifests']:
            visit(item)
        dst.addfile(src.getmember('oci-layout'), src.extractfile('oci-layout'))
        data = json.dumps(index, sort_keys=True).encode()
        member = tarfile.TarInfo('index.json')
        member.size = len(data)
        dst.addfile(member, BytesIO(data))


def assemble(root, inputs, lifecycle):
    def copy(path):
        path = Path(path)
        target = root / path.relative_to('/')
        if target.is_symlink() or target.exists():
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink():
            target.symlink_to(os.readlink(path))
            resolved = Path(os.path.normpath(path.parent / os.readlink(path)))
            if resolved.is_file():
                copy(resolved)
        elif path.is_dir():
            shutil.copytree(path, target, symlinks=True, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        else:
            shutil.copy2(path, target)

    for path in ('bin', 'sbin', 'lib'):
        (root / path).symlink_to('usr/' + path)
    for path in ('etc', 'usr/bin', 'usr/sbin', 'usr/lib', 'usr/local/bin', 'root', 'sys', 'proc', 'dev',
                 'tmp', 'run', 'var/tmp', 'var/log', 'var/lib/bridge', 'var/lib/docker', 'var/lib/containerd',
                 'opt/bridge/guest', 'opt/bridge/k3s-lab', 'opt/bridge/bundle/tools', 'mnt', 'home', 'boot'):
        (root / path).mkdir(exist_ok=True, parents=True)
    (root / 'root').chmod(0o700)
    for path in ('tmp', 'var/tmp'):
        (root / path).chmod(0o1777)
    (root / 'var/run').symlink_to('/run')
    for path in ('passwd', 'group', 'nsswitch.conf', 'gai.conf', 'os-release', 'mke2fs.conf',
                 'systemd/system/bridge-guest.service', 'systemd/system/bridge-state.service',
                 'systemd/system/bridge-infrastructure.service', 'udev/rules.d/61-bridge-control.rules'):
        copy('/etc/' + path)
    for name in ('passwd', 'group'):
        if any(line.split(':')[1] != 'x' for line in (root / 'etc' / name).read_text().splitlines()):
            raise ValueError('unexpected account database')
    (root / 'etc/hosts').write_text('127.0.0.1 localhost\n127.0.1.1 bridge-lab\n::1 localhost\n')
    (root / 'etc/machine-id').touch()
    (root / 'etc/hostname').write_text('bridge-lab\n')
    (root / 'etc/resolv.conf').write_text('nameserver 192.0.2.1\n')
    (root / 'etc/fstab').write_text('/dev/vda / ext4 defaults 0 0\n')
    (root / 'etc/mtab').symlink_to('/proc/self/mounts')
    wants = root / 'etc/systemd/system/multi-user.target.wants'
    wants.mkdir()
    for name in ('bridge-guest.service', 'bridge-infrastructure.service'):
        (wants / name).symlink_to('../' + name)
    for path in ('systemd', 'tmpfiles.d', 'sysctl.d', 'sysusers.d', 'python3.11', 'bridge',
                 'aarch64-linux-gnu/xtables', 'aarch64-linux-gnu/systemd', 'udev/rules.d'):
        copy('/usr/lib/' + path)
    for path in ('dbus-1', 'zoneinfo/Etc/UTC'):
        copy('/usr/share/' + path)
    (root / 'etc/localtime').symlink_to('/usr/share/zoneinfo/Etc/UTC')
    for path in Path('/usr/share/doc').glob('*/copyright'):
        if path.is_file():
            copy(path)
    for path in Path('/usr/lib/aarch64-linux-gnu').glob('libnss_*.so.2'):
        copy(path)
    for path in ('/etc/dbus-1', '/etc/ssl/certs/ca-certificates.crt', '/usr/lib/udev/ata_id',
                 '/usr/lib/udev/scsi_id', '/usr/lib/udev/path_id', '/usr/lib/udev/blkid'):
        if Path(path).exists():
            copy(path)
    commands = ('sh dash bash ls cat mount umount mkdir chmod chown stat findmnt jq sleep grep tr head tail '
                'dirname basename readlink realpath cp mv rm ln ip systemctl systemd-run udevadm python3 python3.11 '
                'dbus-daemon dbus-broker-launch id kmod modprobe depmod sysctl nsenter find df du ps hostname '
                'which env true false date uname test sed awk sort cut touch sync gzip tar xz zstd blkid blockdev '
                'init iptables ip6tables iptables-save iptables-restore ip6tables-save ip6tables-restore '
                'xtables-nft-multi xtables-legacy-multi nft mountpoint mknod ss unshare modinfo').split()
    for name in commands:
        for directory in ('/usr/bin', '/usr/sbin'):
            if (Path(directory) / name).exists():
                copy(Path(directory) / name)
    for link in Path('/etc/alternatives').iterdir():
        if link.name.startswith(('iptables', 'ip6tables', 'awk', 'which')) and link.is_file():
            copy(link)
    for path in ['k3s', 'chart.tgz']:
        copy('/opt/bridge/k3s-lab/' + path)
    copy('/opt/bridge/bundle/tools/helm')
    copy('/usr/local/bin/helm')
    system_images(root / 'opt/bridge/k3s-lab/system.tar')
    for name, pin in {
        'images.json': '77acaea1969f75d6851dec3d8bcc5dbb9b0848dd9da8d9c88f1f5d81719f2f96',
        'values.json': '5e4521151d43bb8418a8e6a6daf2a907b1256d506443fe494c6f5e22302dcba4',
    }.items():
        data = (inputs / name).read_bytes().rstrip()
        if hashlib.sha256(data).hexdigest() != pin:
            raise ValueError('unexpected stripped profile')
        (root / 'opt/bridge/k3s-lab' / name).write_bytes(data)
    shutil.copyfile(lifecycle, root / 'opt/bridge/guest/lifecycle.py')
    for directory in ('/usr/bin', '/usr/sbin', '/usr/lib/systemd', '/usr/lib/bridge', '/usr/lib/udev',
                      '/usr/lib/python3.11/lib-dynload', '/usr/lib/aarch64-linux-gnu/xtables'):
        for target in (root / directory[1:]).iterdir():
            if target.is_symlink() or not target.is_file():
                continue
            source = Path('/') / target.relative_to(root)
            with source.open('rb') as f:
                if f.read(4) != b'\x7fELF':
                    continue
            lines = subprocess.run(['ldd', str(source)], capture_output=True, text=True).stdout.splitlines()
            for line in lines:
                for part in line.split():
                    if part.startswith('/') and Path(part).is_file():
                        copy(Path(os.path.normpath(part)).as_posix().replace('/lib/', '/usr/lib/', 1)
                             if part.startswith('/lib/') else part)
    modules = ('ipt_REJECT nf_conntrack_netlink nfnetlink_acct xt_nfacct virtio_rng configfs binfmt_misc '
               'aes_ce_blk aes_ce_cipher crct10dif_ce ghash_ce polyval_ce sha1_ce sha2_ce sha3_ce sha512_ce '
               'virtio_net virtio_blk virtio_console overlay ext4 crc32c_generic nf_tables nft_ct nft_compat '
               'nft_fib_ipv4 nft_chain_nat nft_masq nft_reject nft_reject_ipv4 nft_nat nft_limit nft_counter '
               'iptable_nat iptable_filter iptable_mangle iptable_raw ip6table_nat ip6table_filter ip6table_mangle '
               'br_netfilter bridge veth dummy vxlan tun ip_set ip6_tables ip_tables nf_conntrack nf_nat '
               'sch_fq_codel sch_ingress cls_bpf configs nfnetlink_log ip_vs ip_vs_rr ip_vs_wrr ip_vs_sh '
               'xt_mark xt_MASQUERADE xt_conntrack xt_addrtype xt_comment xt_statistic xt_tcpudp xt_multiport '
               'xt_physdev xt_REDIRECT xt_nat xt_limit xt_recent xt_CT xt_owner xt_REJECT xt_set xt_connmark').split()
    for name in modules:
        info = subprocess.run(['modprobe', '--show-depends', name], text=True, capture_output=True)
        for line in info.stdout.splitlines():
            if line.startswith('insmod '):
                copy(Path(line.split()[1]).resolve())
    module_root = Path('/usr/lib/modules') / KERNEL
    for name in ('modules.order', 'modules.builtin', 'modules.builtin.modinfo'):
        copy(module_root / name)
    subprocess.run(['depmod', '-b', root, KERNEL], check=True)


def build(output, inputs, script):
    if os.uname().release != KERNEL or os.geteuid() != 0 or not Path('/opt/bridge/k3s-lab/k3s').is_file():
        raise RuntimeError('requires the disposable ARM64 Linux builder')
    for path, pin in {
        '/opt/bridge/k3s-lab/k3s': '089e966dccae8165de3903b19e794b6fa64e5a23a8d9c891d2ad871c7d0daf09',
        '/opt/bridge/k3s-lab/system.tar': 'b6644cac9c60ecfa75ca7575b0599aeff8f0513c9dfa0bdae40bb35aca48f048',
        '/opt/bridge/k3s-lab/chart.tgz': '11cc020b923dd5bc810a6f3b97f236a6e3123ce8ad80791d912c0af760abcca8',
        '/opt/bridge/bundle/tools/helm': '2d776c1ff5653d95010e318d0db08a591cf7f183f4cc75647078de458960b2b9',
        '/usr/lib/bridge/bridge-guest': '61d4482e5f1bc5dd9de3cd99c3ef5c5144ec02a03bfa8d785ebb445975f8d26c',
        '/usr/lib/bridge/check-state': '9734c855a160393978ed4a5b3e5de34996f915b40bd10c3fb390cde8b3f514e9',
        '/boot/vmlinuz-' + KERNEL: '27f833e233753a0a601f3a6792dcd73e2f2c7c8bd30e00b837315c71c5996dcb',
    }.items():
        with open(path, 'rb') as src:
            if hashlib.file_digest(src, 'sha256').hexdigest() != pin:
                raise ValueError('wrong builder input ' + path)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        root = Path(tmp)
        root.chmod(0o755)
        assemble(root, inputs, script)
        with output.open('xb') as disk:
            disk.truncate(BOOT)
        subprocess.run(['mkfs.ext4', '-q', '-F', '-m', '0', '-b', '4096', '-d', root, output], check=True)
        kernel = Path('/boot/vmlinuz-' + KERNEL).read_bytes()
        initrd = Path('/boot/initrd.img-' + KERNEL).read_bytes()
        if BOOT + HEADER.size + len(kernel) + len(initrd) > SIZE:
            raise ValueError('boot data too big')
        with output.open('r+b') as disk:
            disk.seek(BOOT)
            disk.write(HEADER.pack(MAGIC, len(kernel), len(initrd)))
            disk.write(kernel)
            disk.write(initrd)
            disk.truncate(SIZE)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('inputs', type=Path)
    parser.add_argument('lifecycle', type=Path)
    args = parser.parse_args()
    os.umask(0o022)
    build(args.output, args.inputs, args.lifecycle)
