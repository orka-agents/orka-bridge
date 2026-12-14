# Bridge startup measurements · 14 December 2026

[Bridge Agent desktop results](../AGENT.md) cover the current persistent build, the local model and all six app launches. The measurements and build instructions below describe the earlier lab.

[Newer 230 MB guest trials](../PROGRESS.md) compare worker contents, controller startup and staged delivery against the saved Task guest. The earlier measurements below retain their original scope.

[Offline Orka Task results](../TASKS.md) cover six measured fresh boots, the transfer replay and the evidence for each Task. The original desktop and guest measurements below retain their earlier scope.

## Summary

Bridge's ARM64 preview delivered 1,236.2 MB. The new guest and all seven workload images total 247,952,653 bytes, about 80% smaller. Both include local Kubernetes. The lab uses a single-node k3s VM and an offline chart plan. Its disposable local cluster does not cover the production setup, sign-in, task execution, ownership or upgrade contracts. Keep those gates before rollout.

## How the implementation evolved

| Stage | Files or payload | Measurement | Interpretation |
| --- | ---: | --- | --- |
| [Stock preview-3ba375ba](https://github.com/orka-agents/orka-bridge/commit/f23df51938ca6135bb3d754f63b76351efa0bbb0) | 1,236.2 MB | 89.3 s median | Guest service and production journal on a fresh install |
| [Remove old kernel and tools](https://github.com/robert-cronin/orka-bridge/commit/ccb92c9027e4f1b9f32d5f166a5ec953028516b9) and [parallelize imports](https://github.com/robert-cronin/orka-bridge/commit/43e31e367064169c7427f2abbf15d06f9c6aee40) | 1,062.8 MB | 87.0 s median | Same kind path. Small timing gain with significant run-to-run variation |
| [Split k3s guest](https://github.com/robert-cronin/orka-bridge/commit/21ae10e7100470f49ac1b8db80f4e3a86c35ac9c) | 323.3 MB base, 598.7 MB service, 756.7 MB full | 30.8 s full median | Local service, storage, API and image checks. Different endpoint from stock |
| [Prebind local storage](https://github.com/robert-cronin/orka-bridge/commit/757f30138414e83f7b4ea2753521a0a4522585ff) | 757.1 MB full | 25.597 s median | Cold boots ranged from 21.793 to 28.884 s. Three clean restarts took 33.058–53.360 s |
| [Compact virtio and memory restore](https://github.com/robert-cronin/orka-bridge/commit/b67c7c8671c9bd3935a8687ff49a739af92ddc0b) | 680.3 MB full | 24.745 s fresh, 1.661 s disk restore | Six single-use restores on the same machine, each requiring a prior memory save |
| [Direct boot and streaming](https://github.com/robert-cronin/orka-bridge/commit/d6c59af54783523994a5e1488ce3af0ef6d05e6c) | 345.6 MB full | 48.579 s serial, 30.800 s streamed | Controlled 100 Mbps replay through guest service. New image identities, symbols stored separately |
| [Automatic launch and RAM wake](https://github.com/robert-cronin/orka-bridge/commit/0c04a6c50e2bfbc4cc52aa419634e7d9a6157934) | 244.9 MB service, 345.6 MB full | 32.194 s at 100 Mbps, 503 ms wake | Adds fresh live verification. Resident memory is retained |
| [Specialized guest and services](https://github.com/robert-cronin/orka-bridge/commit/fd2966939c02b6d5e2040585fe631a34346dc805) | 147.2 MB service, 248.0 MB full | 27.205 s at 100 Mbps, 108 ms wake | Custom kernel, smaller publisher, selected controller roles and DNS plugins, pre-rendered plan, concurrent live checks |

All times are wall seconds unless marked otherwise. Decimal MB counts the guest artifacts and excludes the desktop shell. The original preview runs used four vCPUs and 6 GiB RAM. Direct-boot automatic trials used four vCPUs and 2 GiB RAM on the same Mac. Do not subtract the stock journal timer from a desktop or network timer. The 100 Mbps replay uses private HTTP socket pairs. At that rate the full 248 MB alone takes 19.84 seconds. Service-only trials omit workers and cannot demonstrate first-task latency.

## Desktop comparison

The two bundles use the same Tauri executable, a separate timing identifier and matching per-guest artifacts. The only window changes relative to the first corrected lab are the test name and opening without focus. Four completed fresh app launches ran one at a time in the order S1, P4, P2, S2. P1 only recorded the first render. P4 is its retry. S3 showed the first view but did not report a verified render within 80 seconds. Both incomplete attempts remain in the data and are excluded from the medians. We cannot tell which step stalled from these traces. S is the 248 MB build and P the previous 345.6 MB build. Another lab instance was already open when testing started. No timed instance used that app's state.

| Two completed runs each, seconds | Previous | Current |
| --- | ---: | ---: |
| Rust main to initial Clusters render, median | 0.443 | 0.522 |
| Rust main to verified render, trials | 18.498 / 21.675 | 17.290 / 16.857 |
| **Rust main to verified render, median** | **20.087** | **17.074** |
| Inner guest startup, median | 19.604 | 16.637 |
| Launch request to timing report, median | 20.160 | 17.538 |

Among completed runs the current median was 15.0% lower. The 248 MB guest finished first in both completed pairs. This small sample describes one Mac and the disposable desktop experiment, with all files available locally. It cannot establish the production first-run saving.

[Desktop runs](desktop.csv) include first-render and ready reports from the real Tauri shell. The shell uses the experimental Clusters page described in [the desktop build notes](../DESKTOP.md). Its clock starts at Rust main. A React callback after two animation frames marks each rendered state. The process column is the external observer's time from process launch to receiving the ready report. The guest column starts before staging local files. The first three smoke runs used the initial build before correcting workspace startup order. Two overlapped other VM tests. They are retained separately from any paired comparison.

One additional 248 MB terminal benchmark took 18.287 s including staging, 17.955 s to verify after helper launch, and 120 ms to wake. It exited normally without opening a window. An earlier launch from a folder protected by macOS privacy controls was blocked before Python could read the runner. Running a local copy outside that folder resolved the access issue.

### Native checks after an observed stalled startup

The first desktop view used a single “Starting Kubernetes…” message from VM launch through the last live check. An interactive launch of the [first corrected build](https://github.com/robert-cronin/orka-bridge/commit/0b0f5282ce252002ca2d006f9741bcf495887162) reached Ready. One background measurement never reported a verified render. The available evidence cannot distinguish a guest failure, a closed window and a missed render for the reported stall.

The updated lab shows elapsed time, image loading, service startup and verification. VM startup gets 75 seconds per attempt, with one automatic retry using a fresh guest on timeout or a protocol error. No action is enabled until live verification passes. A synthetic timeout interrupted a blocked call, ran the second attempt and disarmed the timer. The guest test used the real Apple helper and all seven images.

[Interactive checks](manual-checks.csv) record what the actual window displayed. The first build showed 17.56 s for guest startup, 163 ms for Check health and 134 ms for Test wake. With the progress changes and Rust builds running concurrently, these were 24.54 s, 370 ms and 232 ms. Each wake excluded one second of intentional pause. The displayed guest time excludes earlier app startup. These checks validate the controls, so keep them separate from the paired timing comparison.

## Where the time went

In the instrumented reference run B01, Kubernetes answered at 3.338 s, the chart was installed at 4.181 s and the node was Ready at 5.796 s. The first application pods appeared at 9.820 s. The publisher became ready at 11.357 s, controller initialization completed at 13.367 s and the controller became ready at 15.370 s. The full host challenge completed at 16.159 s. These guest observations are timestamps on a separate clock, not additive durations.

[Trial outcomes](experiments.csv), [guest milestones](guest-phases.csv) and [Kubernetes events](pod-events.csv) cover 21 exploratory runs. Three failed. The fastest single successful trial took 15.824 s versus 16.159 s in B01. The difference is too small to claim a repeatable improvement. Keep the working guest unchanged. The trial scripts were disposable and the CSV includes fingerprints of the instrumented guest sources for identification.

| Trials | Change and outcome |
| --- | --- |
| B01–B05 | B01 watched pod phases. B02 removed the publisher wait and enabled event-driven pod lifecycle updates together. That combination took 29.463 s. B03 shortened status intervals. B04 attempted extra control-plane tracing but the wrapper did not attach. B05 obtained the milestones, then failed the end-to-end host gate. |
| B06–B08 | Raising Kubernetes client request rates moved replica creation earlier. Some pods reached the network plugin before the flannel subnet file existed, triggering retries. Waiting for images alone did not resolve it. Waiting for the subnet fixed that race in B08 but took 23.358 s overall. |
| B09–B13 | B09 put a single-node bridge configuration in the wrong directory and the node timed out. B10 corrected the CNI location during another VM run. B11 used lower request rates. B12 used local containerd import and failed rollout. B13 assigned a fixed publisher service address in the trial. No network or import change qualified for adoption. |
| B14–B18 | Compared fsync on disposable disks with the original full synchronization. Also varied controller client rates, API server concurrency and the initial readiness delay. Image import and pod creation moved earlier, but the remaining controller wait offset most of the gain. The delivered app retains full disk synchronization. |
| B19–B21 | Tested event-driven pod updates, original API request rates and flannel with a network readiness gate on disposable fsync disks. All three ran slower than B01. |

Resource contention, instrumentation, app builds and multiple variables in some trials limit causal inference. Treat these as diagnostic observations. Repeat any promising variant in isolation against matched fresh installations before recommending it. Every shipped test guest uses the prior full live gate. No prepared identity, initialized disk or saved RAM belongs in a download.

## Evidence index

- [Stock, kind, k3s and storage measurements](bridge-boots.csv), [disk resume](bridge-resume.csv), [transfer and staging](bridge-stream.csv), [automatic and custom guest comparisons](bridge-sprint.csv).
- [Earlier guest and host events](earlier-phases.csv), [unbooted base sizes and digests](earlier-bases.csv), [other trial readings](earlier-trials.csv). These are extracted from the available timing files, including partial builds and early unsuccessful attempts. They overlap the curated tables and should never be pooled as independent samples.
- Trial labels and build artifacts are revision-specific. Guest phases use the guest monotonic clock. Pod events use the first recorded event as their relative origin and may arrive out of order. A blank field means that measurement was absent. A failed trial has no verified startup time even if a guest milestone was recorded.
- Keep scopes separate in the PR. A production claim requires matched release builds measured through the actual setup journal, credential ownership, network policy checks, one real completed task, upgrades, sleep and recovery on representative Macs.
