# Bridge direct-boot ARM64 lab

[Bridge Agent desktop results](AGENT.md) cover the current persistent build, the local model and all six app launches. The measurements and build instructions below describe the earlier lab.

[Newer 230 MB guest trials](PROGRESS.md) compare worker contents, controller startup and staged delivery against the saved Task guest. The earlier measurements below retain their original scope.

[Offline Orka Task results](TASKS.md) cover six measured fresh boots, the transfer replay and the evidence for each Task. The original desktop and guest measurements below retain their earlier scope.

This experiment boots a fresh, local, single-node k3s cluster under Apple Virtualization. It uses a custom Linux kernel and a pre-rendered Orka chart. The [previous automatic guest](https://github.com/robert-cronin/orka-bridge/tree/b595b93b9410711e28f747f7c1ae23d17c12bd83/experiments/k3s) remains a separate fallback. Guest images, helpers and pack identities must match their revision.

**Lab only.** The default benchmark uses no installed VM, host directories or model credentials. The separate Task harness runs a real offline Orka container Task. The Bridge bootstrap journal stays absent. The lab bypasses kmx, ownership checks and desktop readiness. Only the release helper's temporary copy changes. There is no release signature, Windows support, signed update chain or recovery path. Do not distribute initialized disks, saved memory or the symbols as part of an install.

## Choose the correct artifact

The [desktop build](DESKTOP.md) opens Bridge and keeps the guest running. The [measurement history](results/README.md) explains the changes and their limits. The terminal benchmark below starts a disposable VM, measures it and exits.

## Terminal benchmark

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

The Linux builder assembles a fresh ext4 root from a limited set of files in a trusted, disposable Debian ARM64 builder. A compact initramfs checks disk serials, locates the named control port and runs the original Bridge early state checks before switching to systemd. Linux has built-in virtio, networking and container support. This kernel is specific to this virtual hardware. A bounded trailer in the disk contains the kernel and initramfs. The lab helper uses a direct Linux boot loader without EFI or GRUB. Mutable cluster state stays on a fresh disk. Each installation gets its own identity.

The stripped images use new local digest references and an offline pull policy. The original profile pin is removed. The builder saves debug information separately by original ELF hash. The host verifies each requested byte range, places it once at its fixed offset in a sparse, raw stage disk, syncs it, then acknowledges a request on a dedicated virtio port. The guest sees a read-only block device. It uses aligned direct reads to avoid stale page cache entries and verifies each archive against the plan inside the pinned base before import. A wrong length, digest, control message or CRI reference fails the run. The experimental shared backing file needs platform qualification before production use.

The guest starts k3s without a dynamic storage provisioner, prebinds two empty local volumes and creates 93 pre-rendered objects during image import. The offline builder renders the pinned chart twice, removes generated fields and requires identical plans. Each fresh boot of an empty installation generates its own values in memory and sends them to kubectl on stdin. No Helm release state is created. Faster single-node reconciliation and health probes keep the original health endpoints. The controller init container bounds DNS waits while checking Workspace Publisher. Assess steady-state overhead before deployment.

Readiness requires a Ready node, Kubernetes `/readyz`, both claims Bound, successful CoreDNS and three Orka deployment rollouts and an Orka API response of `ok`. Each included image must match both CRI digest and config. Reuse also checks the current kernel boot ID and matches Ready pod container IDs to running containers. For both pause modes the guest checks a fresh host challenge, synchronizes its clock within a bounded window and repeats the live checks. Disk saves are single-use and require macOS 14 or newer with native save support. Never restore an older image against newer disks.

## Build the unbooted artifacts

Build only from a trusted copy. The Debian builder runs the pinned Bridge guest and k3s release. Use its original packages and links. The following offline preparation is inherited from the earlier lab.

1. Start with a **disposable unbooted copy** of the ARM64 preview `preview-3ba375ba` after applying the footprint changes. Keep the original intact. The reference numbers used a copy of the released filesystem with those package removals applied offline. Preserve the original blank state, boot assets and GPT. This is a builder operation for a Linux ARM64 VM.
2. Select [k3s v1.35.11+k3s1](https://github.com/k3s-io/k3s/releases/tag/v1.35.11%2Bk3s1). Put `k3s-arm64`, `k3s-airgap-images-arm64.tar` and the [pinned profile](https://raw.githubusercontent.com/kaimahi-agents/kaimahi/eb872e8ba1ea5d28ba4640ef5004715eae2e35b4/internal/kmx/app/offline_profiles/orka-3cb1f0df-native-v1.json) as `kprofile.json` in the inputs directory. The base uses the [offline installation](https://docs.k3s.io/installation/airgap) image mechanism. Its launch flags are in the [server reference](https://docs.k3s.io/cli/server).
3. With the copy's ext4 root mounted on a loop device at `$ROOT`, run `python3.14 experiments/k3s/prepare.py "$INPUTS" "$ROOT/opt/bridge/bundle" "$OUT"` using a new output directory. The builder checks the pinned files and selects just the ARM64 system images for CoreDNS, local storage, busybox and pause. The service and worker packs retain the original Bridge OCI archives. If the verified inputs change, review all pins together.
4. On that disposable copy only, bind the Linux builder's dev, proc and sys filesystems into the chroot for package maintenance. Create an empty `$ROOT/.bridge-disposable-lab` marker. Run `sh experiments/k3s/assemble.sh "$ROOT" "$OUT/base.tar" experiments/k3s/cold_boot.py`. This **removes packages and replaces the guest startup path**. For this direct-boot guest, recreate the blank marker on this same disposable mount and run `sh experiments/k3s/virtio.sh "$ROOT"` while the bindings are still present. This required step targets the pinned ARM64 kernel. It removes selected physical-device drivers, rebuilds module indexes and rebuilds the initramfs with the virtual disk, network and ext4 modules. Requalify this image after kernel or virtual hardware changes. Unmount the bindings. Sync, cleanly remount the root, discard free space using `fstrim` with discard enabled and unmount. Do not boot this master copy or attach a real state disk.
5. On a build host with Python 3.14 and LLVM objcopy for AArch64, extract `images.json`, `values.json` and `chart.tgz` from `base.tar` beside the original packs. Run `python3.14 experiments/k3s/slim.py "$OUT" "$SLIM" --objcopy "$OBJCOPY"` with a fresh output directory. The reference used rust-objcopy from Rust 1.98.0 on Apple silicon. Keep symbols separate from the install. The compact builder verifies both original slim packs, the chart and both slim JSON files.
6. Obtain only the stock CoreDNS manifest from the same k3s release. The reference used `server/manifests/coredns.yaml` below the data directory of a disposable previous lab. Never copy cluster state. Set `DNS_YAML` to that file and `LOCAL` to a new directory. The reference used Helm 4.2.3, Python 3.14.2 with PyYAML 6.0.3 and Go 1.27.5 for Darwin ARM64. With those tools on PATH, run the following commands from this checkout.

```sh
python3.14 -B experiments/k3s/compact.py "$SLIM" "$OUT/chart.tgz" "$LOCAL"
sh experiments/k3s/dns.sh "$LOCAL"
python3.14 -B experiments/k3s/dns_image.py "$LOCAL/coredns" "$DNS_YAML" "$LOCAL"
cp "$SLIM/worker.raw" "$LOCAL/worker.raw"
```

The controller contains the manager and SCM egress proxy. This profile omits orka-admission, provider-auth-proxy, compat-router and orka-host-agent. The publisher retains Git 2.55.0 with its runtime libraries, HTTP helpers, CA bundle and templates. CoreDNS includes plugins used by this profile. Review the actual commands, admission path, TLS, remote publishing and any plugin changes before using a different workload. The original image signatures do not cover these new artifacts.

7. Build the boot assets in a separate disposable Debian 12 ARM64 environment. Use the extracted Debian linux-source-6.12 package (6.12.118-1~deb12u1), GCC 12, make, libc6-dev, libssl-dev, libelf-dev, bc, flex, bison, cpio and xz-utils. Set `LINUX_SOURCE` to the source directory and `BOOT_DIR` to a new, empty, absolute output directory. Run the following as the builder user with ownership of the output directory. The reference initramfs has root ownership.

```sh
LAB="$PWD/experiments/k3s"
(cd "$LINUX_SOURCE" && bash "$LAB/kernel.sh" "$BOOT_DIR")
gcc -Wall -Werror -Os -static -s -o "$BOOT_DIR/init" "$LAB/early.c"
(cd "$BOOT_DIR" && printf 'init\n' | cpio -o -H newc --owner=0:0 --reproducible > initrd)
```

Check the saved kernel configuration and record hashes before moving `Image` and `initrd` to `$LOCAL`. Treat both files as trusted build inputs. The tested Image was 13,490,688 bytes and the initramfs 600,576 bytes. Timestamps can vary across builds.

8. Use a disposable prepared filesystem from step 4 with infrastructure disabled, running its stock 6.12.95+deb12-arm64 builder kernel. Bring in the files from `$LOCAL` and the lab sources. Using Python 3.11 or later, ldd and e2fsprogs, run `python3 experiments/k3s/appliance.py /scratch/appliance.raw "$LOCAL" experiments/k3s/cold_boot.py` as root. Use a new output file and allow scratch space for a temporary root. Only this newly assembled image is used for the lab.
9. On the host run `python3.14 experiments/k3s/sparse.py pack appliance.raw base.spz`. Record the emitted SHA-256 independently. The no-argument entry point pins this lab build. Use an explicit digest for an independently rebuilt base. Restore to a new file with `python3.14 experiments/k3s/sparse.py restore base.spz check.raw --sha256 "$BASE_SHA256"` and compare with `cmp appliance.raw check.raw`. Inspect empty machine ID, state and logs. Filesystem metadata affects the final digest.
10. Use `base.spz`, `$LOCAL/service.raw` and `$LOCAL/worker.raw` for the tests above. Review changed inputs, pack hashes and range hashes together before changing any pins. Only source is stored on the fork.

## Integration boundary

Production needs a supported kmx target, signed manifests, rollback, a safe download cache, restart and interruption testing and a gate for tasks until their worker dependencies are present. Test real sign-in, task execution, network policy, model connectivity, low memory, long sleeps, clock correction, and host updates. No initialized cluster state should be copied between Macs.
