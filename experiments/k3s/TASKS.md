# Running a real Orka container Task on the 248 MB Bridge guest

The [preserved desktop lab](https://github.com/robert-cronin/orka-bridge/tree/adb1cf2232a9bd5d37182ae75f8df0577c235d2f/experiments/k3s) supplied the guest, helper and all seven workload images. The [test driver](qualify.py) builds a separate disposable base. It inserts a [fixed test](task_probe.py) that can run once, after the host has verified the live cluster. The stock lab has no task trigger. Both arms retain the same service and worker packs, k3s, CPU count, memory, imports, Orka deployment and readiness checks.

**Six of six measured Tasks succeeded** on fresh Apple silicon VMs with four vCPUs and 2 GiB of RAM. Each run verified a new Task → Job → Pod chain, the running image digest, exit code zero and a second live cluster check. The guest already contained the required BusyBox image. No extra service or worker image was needed.

| Median time in seconds, three fresh boots per cell | Local files | 100 Mbps replay |
| --- | ---: | ---: |
| Preserved 248 MB guest ready | 17.575 | 26.798 |
| Guest with fixed test ready | 16.923 | 25.825 |
| Task dispatch to observed success | 3.534 | 3.516 |
| **Launch to first successful Task** | **20.608** | **29.610** |
| Launch to verified ownership, image and exit | 20.704 | 29.699 |

The test guest reached readiness 0.652 s earlier with local files and 0.973 s earlier in replay. Three pairs per condition on one machine are too few to establish a speedup. There was no observed startup penalty. Time to first success ranged from 19.813 to 20.723 s locally and 29.330 to 30.272 s in replay. The slowest replay exceeded 30 s.

The preserved payload totaled **247,952,653 bytes**. The separately repacked test payload totaled **247,960,858 bytes**. The 8,205-byte difference includes the test probe and repacking effects. Both used a 44,544,000-byte service pack and a 100,710,400-byte worker pack. The original base was 102,698,253 bytes and the test base was 102,706,458 bytes. This measures the cost of qualifying a fixed container Task, not the eventual size of production sign-in or desktop task support.

[All attempts and receipts](results/task-runs.csv) retain chronological order, timings and the three Kubernetes UIDs for every successful Task. Rows starting with L are local and N denotes private transfer replay. B indicates the baseline and T the test. The helper columns start at native VM helper launch and end at service readiness or first live verification. The paired measurements used one prebuilt helper, four virtual CPUs, 2 GiB RAM and fresh sparse state disks.

- The pilot injected its probe after restoring the original base and spent 0.303 s on that step. Verification finished at 20.357 s. It lacks the separate host success timestamp used by the paired series.
- The host shell stopped before booting LB1 because it rejected an empty argument array. LB1R is its replacement. No VM launched in the failed attempt. No measured Task failed.
- A standalone package acceptance run compiled a fresh helper and reported 16.659 s to readiness, 20.166 s to first success and 20.248 s to verified evidence. This and the pilot are outside the medians.
- The expected BusyBox manifest was `sha256:d82c2ab94640ded77cf76514ce6a84870761105058a4a9e51b05a8a79be97a6c`. The measured test base SHA-256 was `e36264555e8a98ece396e39747854de50bd9045965b3fcde327fb18ac125e06b`.

## What ran

The probe submits a single `core.orka.ai/v1alpha1` Task of type `container` to the Orka API through Kubernetes. It does not create a Job or a Pod. The Orka controller reconciles the Task into a Job, and the Job controller creates the Pod. Its command runs a loop in BusyBox to sum 1 through 100, exits unsuccessfully unless the sum is 5,050 and then prints the result. The check relies on that command and its exit code. No workload logs are collected.

The image is the digest-pinned BusyBox already in the session-loader archive. This is a custom container workload. It does not exercise the general-worker workspace initializer, the AI worker, a model session, Git checkout, credential handling or external connectivity. This is a guest-level measurement. A normal Bridge user still needs the production Run path connected to this backend.

For each success the probe requires the original Task UID and a Succeeded phase, exactly one Job directly controlled by that Task with one success, and exactly one Succeeded Pod directly controlled by that Job. It checks that the live worker image ID matches the manifest digest and the sole container terminated with exit code zero. The packaged probe also checks the scheduled command and image against the submission. The host repeats the existing live health challenge after reading the receipt. Each VM gets new state and a fresh machine identity. No previous cluster is resumed.

## Clock boundaries and controls

- `ready_s` starts just before opening local artifacts or starting private HTTP replay and stops at the successful live cluster challenge. It includes verification, staging, sparse restore, VM launch, imports and service startup. Native helper compilation, shutdown and desktop rendering fall outside this interval.
- `first_success_s` uses the same host clock. It ends when the guest reports observing Succeeded, before the host receives the ownership evidence. The guest queries the Task every 250 ms plus API latency. This is time to observed success.
- `task_s` starts when the host requests the fixed Task immediately after readiness. `verified_s` starts at the original launch and includes the evidence checks. The final health challenge is separate. The three `submit_to_*` fields use the guest's monotonic clock from its create request.
- The preserved image measures readiness alone. Its empty Task columns are intentional. Subtracting the two readiness medians estimates the effect of the test build, with substantial run-to-run noise. The test starts **after** readiness, so this does not measure concurrent startup under load.
- The 100 Mbps runs use [private HTTP range replay](delivery.py) through local socket pairs. They include the full base, service and worker payload, excluding HTTP headers, helper, desktop bundle and verification tooling. There is no public internet traffic, DNS delay or CDN variability in this replay.

## Reproduce on Apple silicon

Use the local [build instructions](README.md) for the unbooted base and matching packs. Set `FILES` to the directory with all three artifacts and `DEBUGFS` to the e2fsprogs debugfs executable. Use Python 3.14 and the Xcode command line tools. Only work with a new test destination. The builder checks the base digest, checks the lifecycle source, changes a private temporary copy and compares its contents with a new sparse restore before reporting the digest. The exact package hash and compressed size can vary with filesystem metadata.

```sh
cd experiments/k3s
python3.14 -B -m unittest discover
python3.14 -B qualify.py "$FILES" --debugfs "$DEBUGFS" --build proof.spz
python3.14 -B qualify.py "$FILES"
python3.14 -B qualify.py "$FILES" --proof proof.spz --sha256 "$PROOF_SHA256"
```

Set `PROOF_SHA256` to the reviewed digest from the build. Add `--rate-mbps 100` to both launch commands for transfer replay. For repeated runs, the same trusted lab helper built with streaming and resident support can be supplied with `--helper`. Run one VM at a time. Every new test launch is disposable. Keep the test image out of production and never substitute it for an installed workspace.
