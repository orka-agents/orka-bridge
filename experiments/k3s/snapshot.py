"""One-use, same-machine restore trials inside a private temporary directory."""
import os
from pathlib import Path
import socket
import stat
import struct
import time


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise RuntimeError('review changed native helper before running the snapshot lab')
    return source.replace(old, new)


def add_port(native, name):
    config = native / 'HelperConfiguration.swift'
    port = """        let verify = VZVirtioConsolePortConfiguration()
        verify.name = "ai.orka.bridge.PORT"
        verify.isConsole = false
        verify.attachment = VZFileHandleSerialPortAttachment(fileHandleForReading: .standardInput,
                                                            fileHandleForWriting: .standardOutput)
        console.ports[1] = verify
"""
    if name not in ('transfer', 'lab'):
        raise ValueError('invalid lab port')
    port = port.replace('.PORT', '.' + name)
    anchor = '        configuration.consoleDevices = [console]'
    config.write_text(replace_once(config.read_text(), anchor, port + anchor))


def enable(native):
    add_port(native, 'lab')
    driver = native / 'VirtualizationDriver.swift'
    source = replace_once(driver.read_text(), '        try configuration.validate()', """        try configuration.validate()
        guard #available(macOS 14, *) else { throw HelperConfigurationError.system }
        try configuration.validateSaveRestoreSupport()""")
    source = replace_once(source, '        vm.start { result in', """        if ProcessInfo.processInfo.environment["LAB_RESTORE"] == "1" {
            labRestore(vm, completion: completion)
            return
        }
        vm.start { result in""")
    source = replace_once(source, """        vm.pause { result in
            let ok = (try? result.get()) != nil
            Self.afterCallback(on: self.queue) { completion(ok) }""", """        vm.pause { result in
            let ok = (try? result.get()) != nil
            Self.afterCallback(on: self.queue) {
                guard ok else { completion(false); return }
                self.labSave(vm, completion: completion)
            }""")
    driver.write_text(source + '\n' + Path(__file__).with_name('Snapshot.swift').read_text())


def check_live(channel):
    challenge = struct.pack('>d', time.time()) + os.urandom(16)
    channel.sendall(challenge)
    answer = channel.recv(32, socket.MSG_WAITALL)
    if len(answer) != 32 or answer[:24] != challenge:
        raise RuntimeError('missing fresh guest verification')
    guest_time, = struct.unpack('>d', answer[24:])
    if not abs(time.time() - guest_time) < 2:
        raise RuntimeError('guest clock out of sync')


def save(root, supervisor, proc):
    snapshot = root / 'paused.vz'
    if snapshot.exists():
        raise FileExistsError('previous snapshot not consumed')
    start = time.monotonic()
    for index, op in enumerate((b'P', b'S'), 1):
        sequence = struct.pack('<Q', index)
        supervisor.sendall(op + sequence)
        if supervisor.recv(9, socket.MSG_WAITALL) != b'K' + sequence:
            raise RuntimeError('pause, snapshot or helper stop failed')
    if proc.wait(timeout=30) != 0:
        raise RuntimeError('helper failed to stop after saving')
    info = snapshot.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size == 0:
        raise RuntimeError('invalid local snapshot')
    print('save seconds', round(time.monotonic() - start, 3), 'bytes', info.st_size, flush=True)
