"""Assemble a separate locally signed macOS Bridge Agent build."""
import argparse
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile

from macos import helper
from prepare import checked

HERE = Path(__file__).resolve().parent
FILES = ('live_desktop', 'live_guest', 'task_probe', 'progressive', 'progress_run', 'qualify',
         'desktop', 'macos', 'prepare', 'snapshot', 'delivery', 'appliance', 'sparse')


def package(app, files, target, pin):
    with (app / 'Contents/Info.plist').open('rb') as f:
        if plistlib.load(f)['CFBundleIdentifier'] != 'ai.orka.bridge.k3sagent':
            raise ValueError('requires isolated Bridge Agent bundle')
    profile = json.loads(checked(files / 'progress.json', pin).read_bytes())
    checked(files / 'proof.spz', profile['base'])
    if target.exists() or target.suffix != '.app' or profile['parts']:
        raise ValueError('choose an unused app path and a persistent single-base guest')
    with tempfile.TemporaryDirectory(dir=target.parent) as t:
        root = Path(t).resolve()
        exe = helper(root, streaming=True, resident=True)
        dest = root / 'Bridge Agent.app'
        shutil.copytree(app, dest, symlinks=True)
        lab = dest / 'Contents/Resources/lab'
        lab.mkdir(mode=0o700)
        for filename in FILES:
            shutil.copyfile(HERE / (filename + '.py'), lab / (filename + '.py'))
        shutil.copy2(exe, lab / 'BridgeLabVM')
        subprocess.run(['swiftc', '-O', '-parse-as-library', HERE / 'LocalModel.swift',
                        '-o', lab / 'LocalModel'], check=True)
        for name in ('proof.spz', 'service.raw', 'worker.raw', 'progress.json'):
            shutil.copyfile(files / name, lab / name)
        (lab / 'pin').write_text(pin)
        for path in (lab / 'LocalModel', dest):
            subprocess.run(['codesign', '--force', '--sign', '-', '--timestamp=none', path], check=True)
        subprocess.run(['codesign', '--verify', '--deep', '--strict', dest], check=True)
        dest.rename(target)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('app', 'files', 'target'):
        parser.add_argument(arg, type=Path)
    parser.add_argument('--pin', required=True)
    options = parser.parse_args()
    os.umask(0o077)
    package(options.app, options.files, options.target, options.pin)
