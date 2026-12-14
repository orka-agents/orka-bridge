"""Assemble the pinned, disposable Apple silicon Bridge Lab desktop build."""
import argparse
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile

from macos import BASE, SERVICE, WORKER, helper
from prepare import checked


def package(app, files, target):
    with (app / 'Contents/Info.plist').open('rb') as src:
        if plistlib.load(src).get('CFBundleIdentifier') != 'ai.orka.bridge.k3slab':
            raise ValueError('requires the isolated Bridge Lab bundle')
    pins = {'base.spz': BASE, 'service.raw': SERVICE, 'worker.raw': WORKER}
    for name, digest in pins.items():
        checked(files / name, digest)
    if target.exists() or target.suffix != '.app':
        raise ValueError('choose a new .app destination')
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        root = Path(tmp).resolve()
        exe = helper(root, streaming=True, resident=True)
        dest = root / 'Bridge Lab.app'
        shutil.copytree(app, dest, symlinks=True)
        lab = dest / 'Contents/Resources/lab'
        lab.mkdir(mode=0o700)
        for filename in ('desktop', 'macos', 'prepare', 'snapshot', 'delivery', 'appliance', 'sparse'):
            shutil.copy2(Path(__file__).with_name(filename + '.py'), lab)
        shutil.copy2(exe, lab / 'BridgeLabVM')
        for name, pin in pins.items():
            shutil.copy2(files / name, lab)
            checked(lab / name, pin)
        subprocess.run(['codesign', '--force', '--sign', '-', '--timestamp=none', dest], check=True)
        subprocess.run(['codesign', '--verify', '--deep', '--strict', dest], check=True)
        dest.rename(target)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('app', 'files', 'target'):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    package(args.app, args.files, args.target)
