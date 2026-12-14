# Bridge ARM64 startup and resume experiments

The experiment boots real single-node k3s and installs the Orka chart from the Bridge preview bundle. It has two endpoints for measurement. The service run proves Kubernetes and Orka can serve without any worker pack. The full run also imports and verifies the five remaining images. Each invocation starts with fresh state. Each invocation ends with a shutdown and disposal. Optional modes measure clean reboots or native memory restores within that installation.

**Keep this out of release builds.** The guest deliberately leaves Bridge's bootstrap journal absent. The lab uses Helm directly with pinned offline values, bypassing the normal kmx installer and its target and ownership checks. It has no sign-in, credentials from the host, task execution, production resume, upgrade or recovery path. The desktop readiness gate remains unchanged. The runner never selects an installed Bridge VM.

## Run on Apple silicon

Use Python 3.14 with `compression.zstd`, the macOS Swift toolchain, virtualization support and enough disk space for temporary sparse disks. Start at the repository root with the three local artifacts. Obtain the base hash independently from the person who built the lab. Use only a trusted base. The lab has no release signature.

```sh
python3.14 experiments/k3s/macos.py base.spz service.raw --sha256 "$BASE_SHA256"
python3.14 experiments/k3s/macos.py base.spz service.raw --worker worker.raw --sha256 "$BASE_SHA256"
```

The runner copies the native helper sources into a temporary directory and adds a read-only third disk there. It compiles and signs that copy locally. The first timing covers compressed digest verification, sparse restore and disk sync. The second runs from native helper launch through the H1 guest service's successful completion. Compilation, staging the packs, acquisition and shutdown are outside those times. The VM uses four CPUs, 6 GiB of memory, a 16 GiB logical OS disk and an empty 32 GiB logical state disk. The lab uses a guest-local dummy interface for Kubernetes. The diagnostic guest never receives a host directory or model credential.

The verified stage disk supplies the controller and publisher on the first pass. With both packs attached, the lab also imports and checks AI worker, general worker, session loader, Vekil and model launcher while the workloads start. The service check requires one Ready node, Kubernetes `/readyz`, bound Orka PVCs, successful CoreDNS and three Orka deployment rollouts and JSON status `ok` from Orka's proxied `/readyz`. Each included image must pass both archive hashing and exact CRI reference/config checks.

## Prebind storage and measure a reboot

Rebuild the unbooted base with the matching guest script first. Use the same service and worker files as the original full run.

```sh
python3.14 experiments/k3s/macos.py base.spz service.raw --worker worker.raw --sha256 "$BASE_SHA256" --prebind --restarts 3
```

`--prebind` enables a full cold run with two empty local volumes and claims created as soon as the Kubernetes API responds. The guest asks the persistent volume controller to reconcile once a second. It starts Helm during service image import and checks controller startup and readiness every second, preserving the startup time budget and health endpoint. Publisher and egress readiness use the same cadence. A non-root init container uses the existing offline BusyBox image to check Publisher health before the controller requests capabilities. Every image must still pass its digest and config checks. The Helm post-renderer requires the pinned controller template and rejects an unexpected probe layout. These settings are specific to this single-node experiment. Check the extra steady-state work before considering this for a desktop release.

The host appends one marker sector to the disposable staging disk. The packs stay unchanged. Omitting both flags runs the original cold mode. Each invocation starts with new disks, a new machine identity and new cluster state. The optional restart count (0–10) repeats a normal VM boot after each clean shutdown, reusing only that invocation's disks. Restarts require the guest to have finished the first full install. They check that Kubernetes reports the current kernel boot ID and that Ready pod container IDs are running in the local runtime, then verify storage, rollouts, service health and all seven images.

Do not distribute the initialized disks. They contain a unique cluster's private state. A restart here measures a new boot of the same installation. The reboot mode uses no saved memory. User workspaces, model connections and production resume remain outside the experiment. Only the unbooted base and verified packs are suitable inputs to another local trial.

## Save and resume a local lab VM

Use the matching guest and the two original packs. This opt-in path requires Apple silicon, macOS 14 or newer and a VM configuration that passes the framework's save and restore validation. This experiment never opens or saves an installed Bridge VM. It creates a private temporary directory per invocation.

```sh
python3.14 experiments/k3s/macos.py base.spz service.raw --worker worker.raw --sha256 "$BASE_SHA256" --prebind --memory-gib 2 --snapshots 2 --pause-seconds 5
```

The first startup installs a fresh cluster. Each subsequent trial pauses the live guest, saves it, stops the helper, waits the requested interval and launches a new helper. The new helper uses the same machine ID, disks, EFI and memory configuration. It [restores the paused VM](https://developer.apple.com/documentation/virtualization/vzvirtualmachine/restoremachinestatefrom%28url%3Acompletionhandler%3A%29) and resumes it. Each save file is consumed once. A failed attempt fails the benchmark and the runner discards the private installation. Memory images contain private runtime state and must stay on the originating machine.

The helper adds a lab-only virtio port to its temporary configuration. On reconnection the guest restarts the Bridge endpoint, and the host repeats the serve handshake with the original boot identity. A fresh challenge advances the isolated guest clock if necessary. The guest validates the current node boot ID, running container IDs, rollouts, volume claims, all seven exact image identities, the Kubernetes API and the Orka response before replying. The host checks the challenge and clock. A stale service status or an old reply cannot satisfy these checks.

- **Verified seconds** covers helper launch through the fresh checks. The earlier guest service time is printed separately.
- **Save seconds** includes pause, save, stop and helper exit. It excludes the selected idle interval. Save bytes are temporary local storage, excluded from download size.
- **Memory** can be set from 2 to 6 GiB. The small configuration measures an idle cluster only. Test task capacity before choosing a default.
- **Pause seconds** accepts 1–180. Long sleeps, host upgrades, personal data, in-flight tasks and interrupted saves need separate recovery testing. Never restore an older memory image against newer disks.

The mode changes only the copied Swift helper and the lab guest. The shipping app keeps its existing lifecycle. Keep `--snapshots` and `--restarts` separate so boot and restore timings remain distinguishable.

## Prepare the lab artifacts

1. Start with a **disposable unbooted copy** of the ARM64 preview `preview-3ba375ba` after applying the footprint changes. Keep the original intact. The reference numbers used a copy of the released filesystem with those package removals applied offline. Preserve the original blank state, boot assets and GPT. This is a builder operation for a Linux ARM64 VM.
2. Select [k3s v1.35.11+k3s1](https://github.com/k3s-io/k3s/releases/tag/v1.35.11%2Bk3s1). Put `k3s-arm64`, `k3s-airgap-images-arm64.tar` and the [pinned profile](https://raw.githubusercontent.com/kaimahi-agents/kaimahi/eb872e8ba1ea5d28ba4640ef5004715eae2e35b4/internal/kmx/app/offline_profiles/orka-3cb1f0df-native-v1.json) as `kprofile.json` in the inputs directory. The base uses the [offline installation](https://docs.k3s.io/installation/airgap) image mechanism. Its launch flags are in the [server reference](https://docs.k3s.io/cli/server).
3. With the copy's ext4 root mounted on a loop device at `$ROOT`, run `python3.14 experiments/k3s/prepare.py "$INPUTS" "$ROOT/opt/bridge/bundle" "$OUT"` using a new output directory. The builder checks the pinned files and selects just the ARM64 system images for CoreDNS, local storage, busybox and pause. The service and worker packs retain the original Bridge OCI archives. If the verified inputs change, review all pins together.
4. On that disposable copy only, bind the Linux builder's dev, proc and sys filesystems into the chroot for package maintenance. Create an empty `$ROOT/.bridge-disposable-lab` marker. Run `sh experiments/k3s/assemble.sh "$ROOT" "$OUT/base.tar" experiments/k3s/cold_boot.py`. This **removes packages and replaces the guest startup path**. For the reduced VirtIO guest, recreate the blank marker on this same disposable mount and run `sh experiments/k3s/virtio.sh "$ROOT"` while the bindings are still present. This optional step targets the pinned ARM64 kernel. It removes selected physical-device drivers, rebuilds module indexes and rebuilds the initramfs with the virtual disk, network and ext4 modules. Requalify this image after kernel or virtual hardware changes. Unmount the bindings. Sync, cleanly remount the root, discard free space using `fstrim` with discard enabled and unmount. Do not boot this master copy or attach a real state disk.
5. Pack the unmounted disk using `python3.14 experiments/k3s/sparse.py pack "$RAW" "$OUT/base.spz"`. Record the emitted SHA-256. Preserve it with a trusted manifest. The experimental format stores ordered, bounded data extents and reconstructs holes. Compare a restored disk against the raw source before use. The runner expects the specific service and worker hashes pinned in `macos.py`.
6. Run `python3.14 -m unittest discover -s experiments/k3s` and repeat cold boots with a fresh state disk. The supplied runner handles disposal.

## Integration boundary

The next production step is a supported kmx local k3s target with isolated credentials and installation ownership. It needs persistent state and restart tests, a supported store and worker path, signed layer manifests, resumable downloads, and a task gate until the necessary worker layers are present. Keep model setup and task readiness separate. A service-only measurement does not certify the first task. The lab receives pre-staged disk packs and does not download them during the run.
