# Bridge k3s lab · time to a working Orka Task

The reduced guest saved **18,001,829 bytes (7.3%)** against the [preserved Task guest](TASKS.md). All 15 fresh boots in the paired series ran a verified Orka container Task. The results below are for the Apple silicon lab. They measure the path from opening the artifacts to an offline Task. Bridge sign-in and the time to see a result in the desktop app remain open.

## Results

Median host seconds for three trials per row, with a range for the first successful Task. The 100 Mbps rows include a simulated download.

| Files and guest | Payload (MB) | Live ready | First Task | Verified | First Task range |
| --- | ---: | ---: | ---: | ---: | ---: |
| Local · saved | 247.961 | 20.594 | **23.793** | 23.895 | 21.309–27.461 |
| Local · reduced + cache | 229.959 | 19.196 | **23.106** | 23.278 | 18.587–24.694 |
| 100 Mbps · saved | 247.961 | 27.718 | **31.514** | 31.614 | 30.356–31.620 |
| 100 Mbps · reduced + cache | 229.959 | 24.394 | **27.717** | 27.819 | 27.642–28.224 |
| 100 Mbps · reduced + cache + split | 230.140 | 23.168 | **26.713** | 26.932 | 26.055–28.943 |

The single-base candidate cut median first Task time by 0.687 s locally and 3.797 s in replay. The paired savings in run order were +2.767, +0.687, +2.722 s locally and +3.290, +3.978, +2.639 s in replay. Host conditions changed during testing. For example, the same local control ranged from 21.309 to 27.461 s. Use the paired results alongside the [previous run](TASKS.md), which recorded 20.608 s locally and 29.610 s at 100 Mbps on the saved guest. The sample does not establish a general startup improvement.

Splitting the base moved median helper launch from 8.456 to 2.344 s at 100 Mbps. The corresponding first Task differences were +1.511, -1.301, +1.662 s, where positive favors splitting. The launch advantage did not carry through consistently. The simpler single-base lab package is the one to try first. Keep the saved guest for comparison and for anything requiring its original tool set.

Outside the paired series, the standalone launcher compiled a new helper and reached readiness at 15.324 s and a successful Task at 18.892 s. A fresh build combining the split base, memory cache and AI image smoke command reached readiness at 15.215 s and success at 18.809 s using local files. The rebuilt worker and service packs matched the paired candidate byte for byte. The smoke command differs from the arithmetic workload.

## How this fits the Bridge roadmap

Tom Gamble's [roadmap](https://github.com/orka-agents/orka-bridge/commit/31518faa58a6fb3cbb55f72065b98be38fd073b3) and [first-run issue #299](https://github.com/orka-agents/orka-bridge/issues/299) proposed measuring k3s after tackling the duplicate kind image. [PR #319](https://github.com/orka-agents/orka-bridge/pull/319) addressed that duplication. These experiments contribute a guest benchmark for that discussion. The team can use the worker, startup and delivery measurements independently.

Both sides of this comparison already use k3s. See the [earlier progression from the kind preview](results/README.md) and the [unchanged Task baseline](https://github.com/robert-cronin/orka-bridge/blob/9cba6cc91cf90550aad653ed58d273080dfbf058/experiments/k3s/TASKS.md). Measurements across those earlier versions span different features and clocks. This round cannot isolate the effect of a Kubernetes distribution switch.

A useful shared acceptance test would start at the first click in Bridge and end when the app displays a successful signed-in agent result. The [existing guest](https://github.com/orka-agents/orka-bridge/blob/f23df51938ca6135bb3d754f63b76351efa0bbb0/images/guest/lifecycle.py#L376-L404) expects a kind context and a Docker node. Its [Copilot setup](https://github.com/orka-agents/orka-bridge/blob/f23df51938ca6135bb3d754f63b76351efa0bbb0/images/guest/README.md#L132-L140) depends on provisioning the credential mount before node creation. Agree on equivalent kmx ownership and context handling, credential isolation, network policy, upgrade and recovery behavior, and test the usual Mac and Windows walks before considering a default change. No application code or release manifests change here.

## Three experiments

### Worker contents

[The builder](worker_profile.py) starts from the exact offline AI archive, checks the layer hashes, selects runtime files, resolves ELF libraries and symlinks, and generates one compressed OCI layer and new digest-pinned references. All seven archives still arrive. The other six are byte-identical. The AI archive falls from 76,267,520 to 58,265,600 bytes, down 23.6%. The worker pack falls from 100,710,400 to 82,708,480 bytes. The service pack stays at 44,544,000 bytes. This narrows the command set. For instance Perl and package-management tools are absent. A full dependency and license review is needed before distribution.

The first build stopped at a missing Tk library. The reduced profile omits the unusable Python Tk extension. Trial w01 reached a healthy cluster but the command failed. The test expected a writable scratch directory. No exit detail proves that was the cause. After explicitly creating the directory, w03 and w04 both passed using the reduced and original AI images respectively. These Orka container Tasks test the worker executable's presence, shell, Python imports, SQLite, TLS trust store, Node and locale data. They override the image command. Neither invokes an AI session. Trial w02 ran the standard arithmetic Task against a cluster with the reduced archive.

### Controller startup and disk traffic

On the instrumented control c01, the controller Pod appeared at guest second 9.975. In c02, a higher Kubernetes controller-manager client budget and a single-node CNI brought that forward to 4.593. Controller readiness moved from 16.539 to 16.851. First Task success moved from 20.947 to 20.885 host seconds. The early Pod gain disappeared by the time the service could accept work. We left the default Flannel network and controller-manager limits intact in the paired trials.

The cache profiles put the guest's containerd directory on a size-limited 850 MiB tmpfs inside the same 2 GiB of RAM. Image imports and container writes then compete with the cluster for memory. The directory is volatile, includes writable container state, and cannot support durable restarts. The builder guards against reuse. These fresh boot tests cannot establish memory headroom for realistic tasks. Compare peak RSS, OOM behavior and image eviction under longer workloads before deciding whether any narrower temporary cache would be useful.

### Starting the VM earlier

[The transfer driver](progressive.py) splits the base into a 26.8 MB boot image, compressed k3s and the DNS archive. A single download queue keeps the same aggregate rate. The helper can launch while later components arrive. The host verifies the manifest and digests, then writes the decoded parts into separate aligned ranges on a read-only guest staging disk. The guest verifies each digest again before use. The first version (p1) tried to add DNS after starting k3s. The DNS image gate timed out at guest second 28.526. The corrected sequence (p2) gives k3s its DNS archive before server startup. It preserves the existing image checks. Splitting the image adds roughly 181 kB to the total payload.

Launching the VM only starts Linux. k3s still needs its executable and DNS, and Orka must pass its full readiness checks. The slower p2 pilot took 36.670 seconds to its first Task versus 33.060 for bp2. The paired staged runs add the volatile containerd directory. Comparing those with the cache runs isolates the staged packaging better than comparing them with the original alone.

## Measurement notes

Each paired launch uses fresh disposable state, four virtual CPUs, 2 GiB RAM, one prebuilt Apple Virtualization helper and the same [fixed Task](TASKS.md). The host starts timing before artifact access, verifies live services and all images, then asks Orka to run a container Task summing 1 through 100. The command checks for 5,050. The guest observes Succeeded, validates the Task → Job → Pod ownership chain, live command, image digest and exit code, and the host repeats the live health challenge. No model, external endpoint or desktop interaction is involved. One VM runs at a time. The order alternates locally and rotates in three replay blocks. Three observations per cell on a variable-load Mac describe this run only.

- [All attempts](results/progress-runs.csv) are ordered by trial directory creation, including the rejected build, unsuccessful attempts, diagnostic runs and separate package check. The paired group alone supplies the medians. The payload excludes the host helper and each new local profile manifest (737 or 1,172 bytes). Replay uses one private HTTP range stream at 100 decimal Mbps via socket pairs, without CDN latency, TLS or internet traffic.
- Host seconds start at launch. The base and helper fields indicate completion of the base transfer and entry to native launch. The k3s and DNS fields record when their parts are staged. Readiness, first observed success and verified proof share the same origin. Task seconds run from dispatch to observed success. The accepted, succeeded and verified fields use the guest's submission clock. Wall time, where available, includes teardown. Blank fields mean unavailable or inapplicable.
- [Guest events](results/progress-phases.csv) are measured in guest monotonic seconds. Sequence gives log order. The instrumented profiles append selected controller log events retrospectively. Diagnostics use a pre-restored disk with extra observers and exclude restore time. Keep those times separate from the packaged runs. The standalone acceptance launcher cleans up the temporary disks and yields a host receipt only.

Diagnostic profile names describe changes relative to c01. The labels qps and balanced set controller-manager QPS/burst to 100/300 and 60/200 respectively. The label cni uses a local bridge with host-local addressing instead of Flannel. The flannel trial waits for the subnet file. In the diagnostic group only, cache moves temporary import archives to the run directory and cached uses tmpfs for containerd. The label metric adds controller log milestones. The label wkr selects the reduced worker. The labels verifyworker and smoke exercise the AI image with the initial and corrected commands.

## Repeating the experiment

Use the [Task build instructions](TASKS.md#reproduce-on-apple-silicon) to obtain the unbooted proof base and the two matching raw archives. The builder expects all three together in a private directory named by PROOF_FILES. It checks the exact proof SHA-256, both archives and the internal inputs. An independently repacked filesystem may have a different hash. Stop and review it if the pins differ. These experiments publish code and measurements only. No VM, user state, kubeconfig or model credentials belong in Git.

From the experiments/k3s directory on an Apple silicon Mac with Python 3.14, Xcode command line tools and e2fsprogs, set DEBUGFS to the debugfs executable and GUEST to a new directory. The builder touches a disposable disk copy. The default build creates the reduced single-base cache profile. Set PROFILE_SHA256 to the reviewed profile digest printed by the build.

```sh
python3.14 -B -m unittest discover
python3.14 -B progressive_build.py "$PROOF_FILES" "$GUEST" --debugfs "$DEBUGFS"
python3.14 -B progress_run.py "$GUEST" --sha256 "$PROFILE_SHA256"
python3.14 -B progress_run.py "$GUEST" --sha256 "$PROFILE_SHA256" --rate-mbps 100
```

The builder also accepts --profile slim (reduced worker only), stream (split base), cache (volatile containerd) or stream-cache (both). Each of those includes the reduced worker. Use --worker-smoke on a separate build for the AI image check, optionally with --profile original for the original worker. These controls select benchmark builds. The packaged launcher needs no configuration. For the saved control run qualify.py with the original proof and its trusted hash as in [the previous task report](TASKS.md). Alternate the builds, keep the host load stable and retain failures. Helper compilation is outside the measured interval.
