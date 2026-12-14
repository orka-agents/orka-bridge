# Bridge direct-boot ARM64 lab

This experiment boots a fresh, local, single-node k3s cluster under Apple Virtualization. It installs the preview Orka chart with Helm. The earlier [16 GiB guest and original packs](https://github.com/robert-cronin/orka-bridge/tree/b8f172e29008743bee6f56e881518a41498d5c24/experiments/k3s) remain a separate fallback. Guest images, helpers and pack identities must match their revision.

**Lab only.** No installed VM, host directories, model credentials or real tasks are used. The Bridge bootstrap journal stays absent. The lab bypasses kmx, ownership checks and desktop readiness. Only the release helper's temporary copy changes. There is no release signature, Windows support, signed update chain or recovery path. Do not distribute initialized disks, saved memory or the symbols as part of an install.

## Default experience

Place the matching unbooted `base.spz`, `service.raw` and `worker.raw` alongside the checkout's top-level files. Run `python3.14 -B experiments/k3s/macos.py` with no settings. The packaged lab's launcher does this automatically. It verifies the pinned base, starts the VM while staging the packs, checks the entire cluster and demonstrates one idle pause and live wake in the same process. Only this disposable idle trial uses a timer to simulate inactivity.

In Bridge, keep these decisions automatic. Begin acquisition during setup, prioritize the service, stage workers in the background and let admitted jobs finish. Closing a window alone cannot establish idleness. Retain a healthy VM while the app is open, gate pause on no ongoing work and revalidate on demand. Full quit releases memory. The production app still needs its normal credential, ownership, task and recovery contracts implemented for this backend.

## Diagnostic comparisons on Apple silicon

Use Python 3.14 with `compression.zstd`, the macOS Swift toolchain and virtualization support. Use trusted, unbooted lab artifacts and a separately verified base digest. The helper builds and signs locally. All trials create a private temporary installation with four CPUs, 2 GiB of RAM by default, a 2 GiB logical root and a separate 32 GiB sparse state disk. The lab uses a dummy interface inside the guest. Each invocation discards the temporary installation.

```sh
python3.14 -B -m unittest discover -s experiments/k3s
lab() {
    python3.14 -B experiments/k3s/macos.py base.spz service.raw --sha256 "$BASE_SHA256" "$@"
}
lab --stream --rate-mbps 100
lab --worker worker.raw --rate-mbps 100
lab --worker worker.raw --stream --rate-mbps 100
lab --worker worker.raw --stream --lazy general --rate-mbps 100
lab --worker worker.raw --stream --lazy ai --rate-mbps 100
lab --worker worker.raw --snapshots 2 --pause-seconds 5
lab --worker worker.raw --resident 5 --pause-seconds 5
lab --worker worker.raw --restarts 1
```

| Mode | What it verifies |
| --- | --- |
| No worker file | Controller and publisher, Kubernetes and Orka service readiness |
| Worker file | The same checks and all five worker-side images |
| `--stream` | Starts the VM after the base, overlaps range delivery and guest startup |
| `--lazy general` or `--lazy ai` | Waits for service readiness before requesting that worker, session loader, Vekil and model launcher. Skips the other worker and repeats service checks after import |
| `--snapshots N` | Saves local memory, exits the helper, waits and restores on the same Mac |
| `--resident N` | Pauses the VM in RAM inside the same helper. The process stays alive and retains memory |
| `--restarts N` | Clean shutdown followed by booting the same installation |

The three reuse modes are mutually exclusive and require both packs. Resident wake works with streamed or static staging. Disk restore and clean restart require static staging. Each accepts 1–10 trials. Pause intervals are 1–180 seconds. The lab accepts 2–6 GiB RAM. Measure task capacity separately.

## What gets timed

- **Total cold seconds** starts before the first transfer or local staging and ends at guest readiness. It includes hash verification, sparse restore, extraction, VM launch and the indicated checks. It excludes helper compilation, shutdown and any save. **Lab seconds** starts at helper launch. **Restore seconds** measures base verification, sparse reconstruction and boot payload extraction.
- **Rate replay** uses real HTTP 206 responses over private socket pairs with one throttled source at a time. No TCP listener or external requests are involved. The optional rate is decimal Mbps (5–10000). This is a controlled replay from local files. It does not measure a CDN, latency, retries or WAN throughput. The byte count covers artifact payloads only. Omit the flag for local tests.
- **Service ready seconds** in lazy mode ends when the guest signals the first successful service check. The final timing includes the selected worker import and another service check. Neither endpoint proves first-task latency.
- **Verified seconds** includes fresh checks following the initial install and each disk restore. **Resident verified seconds** starts at the resume command and includes the same challenge. The native resume acknowledgment, pause, save size and save duration are separate measurements. Idle time is excluded. A resident guest already paid for its initial boot.

## Data path and health gates

The Linux builder assembles a fresh ext4 root from a limited set of files in a trusted, disposable Debian ARM64 builder. It retains the Bridge early state checks, guest endpoint, initramfs and kernel. A bounded trailer in the disk contains the kernel and initramfs. The lab helper uses a direct Linux boot loader without EFI or GRUB. Mutable cluster state stays on a fresh disk. Each installation gets its own identity.

The stripped images use new local digest references and an offline pull policy. The original profile pin is removed. The builder saves debug information separately by original ELF hash. The host verifies each requested byte range, places it once at its fixed offset in a sparse, raw stage disk, syncs it, then acknowledges a request on a dedicated virtio port. The guest sees a read-only block device. It uses aligned direct reads to avoid stale page cache entries and verifies each archive against the plan inside the pinned base before import. A wrong length, digest, control message or CRI reference fails the run. The experimental shared backing file needs platform qualification before production use.

The guest starts k3s without a dynamic storage provisioner, prebinds two empty local volumes and starts Helm during image import. Faster single-node reconciliation and health probes keep the original health endpoints. The controller init container bounds DNS waits while checking Workspace Publisher. Assess steady-state overhead before deployment.

Readiness requires a Ready node, Kubernetes `/readyz`, both claims Bound, successful CoreDNS and three Orka deployment rollouts and an Orka API response of `ok`. Each included image must match both CRI digest and config. Reuse also checks the current kernel boot ID and matches Ready pod container IDs to running containers. For both pause modes the guest checks a fresh host challenge, synchronizes its clock within a bounded window and repeats the live checks. Disk saves are single-use and require macOS 14 or newer with native save support. Never restore an older image against newer disks.

## Build the unbooted artifacts

Build only from a trusted copy. The Debian builder runs the pinned Bridge guest and k3s release. Use its original packages and links. The following offline preparation is inherited from the earlier lab.

1. Start with a **disposable unbooted copy** of the ARM64 preview `preview-3ba375ba` after applying the footprint changes. Keep the original intact. The reference numbers used a copy of the released filesystem with those package removals applied offline. Preserve the original blank state, boot assets and GPT. This is a builder operation for a Linux ARM64 VM.
2. Select [k3s v1.35.11+k3s1](https://github.com/k3s-io/k3s/releases/tag/v1.35.11%2Bk3s1). Put `k3s-arm64`, `k3s-airgap-images-arm64.tar` and the [pinned profile](https://raw.githubusercontent.com/kaimahi-agents/kaimahi/eb872e8ba1ea5d28ba4640ef5004715eae2e35b4/internal/kmx/app/offline_profiles/orka-3cb1f0df-native-v1.json) as `kprofile.json` in the inputs directory. The base uses the [offline installation](https://docs.k3s.io/installation/airgap) image mechanism. Its launch flags are in the [server reference](https://docs.k3s.io/cli/server).
3. With the copy's ext4 root mounted on a loop device at `$ROOT`, run `python3.14 experiments/k3s/prepare.py "$INPUTS" "$ROOT/opt/bridge/bundle" "$OUT"` using a new output directory. The builder checks the pinned files and selects just the ARM64 system images for CoreDNS, local storage, busybox and pause. The service and worker packs retain the original Bridge OCI archives. If the verified inputs change, review all pins together.
4. On that disposable copy only, bind the Linux builder's dev, proc and sys filesystems into the chroot for package maintenance. Create an empty `$ROOT/.bridge-disposable-lab` marker. Run `sh experiments/k3s/assemble.sh "$ROOT" "$OUT/base.tar" experiments/k3s/cold_boot.py`. This **removes packages and replaces the guest startup path**. For this direct-boot guest, recreate the blank marker on this same disposable mount and run `sh experiments/k3s/virtio.sh "$ROOT"` while the bindings are still present. This required step targets the pinned ARM64 kernel. It removes selected physical-device drivers, rebuilds module indexes and rebuilds the initramfs with the virtual disk, network and ext4 modules. Requalify this image after kernel or virtual hardware changes. Unmount the bindings. Sync, cleanly remount the root, discard free space using `fstrim` with discard enabled and unmount. Do not boot this master copy or attach a real state disk.
5. On a build host with Python 3.14 and LLVM objcopy for AArch64, extract `images.json` and `values.json` from `base.tar` beside the original packs. Run `python3.14 experiments/k3s/slim.py "$OUT" "$SLIM" --objcopy "$OBJCOPY"` with a new output directory. The test used the LLVM objcopy packaged as rust-objcopy with Rust 1.98.0 for Apple silicon. Use matching tools. Compare both pack hashes against `macos.py` and both JSON hashes against `appliance.py`. Tool versions can change the bytes. Review any mismatch before repinning the complete set, including range hashes in `delivery.py`.
6. Use a separate disposable Linux ARM64 builder running the prepared kernel. Use a copy of the prepared filesystem with the VirtIO step completed. Keep Bridge infrastructure disabled in this builder, or use an offline chroot with the same kernel and mounted dev, proc and sys. Make the two slim JSON files and lab sources available. As root run `python3 experiments/k3s/appliance.py /scratch/appliance.raw "$SLIM" experiments/k3s/cold_boot.py`. The output must be a new regular file, with scratch space for a temporary root. This step requires Python 3.11 or later, ldd, kmod and e2fsprogs. Only the newly assembled image is used. Keep the trusted builder and its initramfs private.
7. On the host run `python3.14 experiments/k3s/sparse.py pack appliance.raw base.spz`. Record the emitted SHA-256 independently. The no-argument entry point pins this lab build. Use an explicit digest for an independently rebuilt base. Restore to a new file with `python3.14 experiments/k3s/sparse.py restore base.spz check.raw --sha256 "$BASE_SHA256"` and compare with `cmp appliance.raw check.raw`. Check the empty machine ID, state and log directories before using the base. Filesystem metadata can change the base hash across builds.
8. Run the tests and the trials above using the new base, `$SLIM/service.raw` and `$SLIM/worker.raw`. Keep `$SLIM/symbols` outside the install. Only source is stored on the fork.

## Integration boundary

Production needs a supported kmx target, signed manifests, rollback, a safe download cache, restart and interruption testing and a gate for tasks until their worker dependencies are present. Test real sign-in, task execution, network policy, model connectivity, low memory, long sleeps, clock correction, and host updates. No initialized cluster state should be copied between Macs.
