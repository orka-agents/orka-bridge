extension VirtualizationDriver {
    private func labRestore(_ vm: VZVirtualMachine, completion: @escaping (Bool) -> Void) {
        guard #available(macOS 14, *) else { completion(false); return }
        vm.restoreMachineStateFrom(url: URL(fileURLWithPath: "paused.vz")) { error in
            Self.afterCallback(on: self.queue) {
                guard error == nil, vm.canResume else { completion(false); return }
                vm.resume { outcome in
                    let ok = (try? outcome.get()) != nil
                    Self.afterCallback(on: self.queue) { completion(ok) }
                }
            }
        }
    }

    private func labSave(_ vm: VZVirtualMachine, completion: @escaping (Bool) -> Void) {
        guard #available(macOS 14, *), vm.state == .paused else { completion(false); return }
        vm.saveMachineStateTo(url: URL(fileURLWithPath: "paused.vz")) { error in
            Self.afterCallback(on: self.queue) { completion(error == nil) }
        }
    }
}
