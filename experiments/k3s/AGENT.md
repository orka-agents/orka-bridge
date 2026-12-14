# Bridge Agent on Apple silicon

This macOS build runs an Orka AI Task in the Bridge window. Open **Clusters**, edit the prompt and choose **Run agent**. The default uses the Mac's on-device model. The workspace, local agent, Kubernetes Task records and latest successful answer persist across a full quit and reopen. The installed preview uses a different application identifier and stays separate.

The experiment follows [the k3s question in issue #299](https://github.com/orka-agents/orka-bridge/issues/299). Both the [earlier Task benchmark](PROGRESS.md) and this build use k3s. The earlier 230 MB download tests ran an arithmetic Task in a container. This round measures the actual desktop with its files already on disk and the Mac model available.

## Six app launches

On one Apple M5 Mac with 32 GB RAM, median launch to a visible answer was **24.861 s fresh** and **35.295 s after a full quit**. The median from the native Run handler to a rendered answer was **5.959 s** over all six runs. The median model helper took **1.339 s** including startup, local model access and generation. The worker image and boot artifacts total **229,961,599 bytes**, across the base, service pack, worker pack and profile manifest. The complete unpacked app including this guest measured 276,907,205 bytes by file size. Both figures exclude the Apple model that was already on this Mac and expanded workspace data.

| Launch | Cluster shown | Local model | Run to visible answer | Launch to visible answer |
| --- | ---: | ---: | ---: | ---: |
| cold1 | 17.715 | 1.305 | 5.416 | 23.131 |
| saved1 | 26.612 | 0.972 | 5.552 | 32.165 |
| cold2 | 18.494 | 1.373 | 6.366 | 24.861 |
| saved2 | 29.762 | 1.217 | 5.533 | 35.295 |
| cold3 | 80.201 | 2.118 | 7.476 | 87.677 |
| saved3 | 29.604 | 2.013 | 8.737 | 38.342 |

[All timings](results/agent-app.csv) use milliseconds. Cold3 is retained. The guest reported ready at 18.490 s and the app reported the first ready paint at 80.201 s. The window was inspected during that delay. The data do not establish a cause. Repeated animation-frame callbacks can be delayed when a window is hidden. Some runs overlapped builds or tests. The small sample and variable machine load rule out a general speed claim. Reopening the saved cluster took longer in the median. These runs include no internet download, manual typing or cloud sign-in time.

The wall timer starts immediately before spawning the actual app executable. The example launch requests one fixed local question about bridge expansion joints after the first ready render. The main process records two animation frames after React receives the result. This approximates display time. The wall timer ends when the harness observes that event. The main timer starts inside Rust. The guest timer starts in the desktop driver. The worker timer in the driver includes provider and Agent setup, Task submission, model round trip and evidence checks. Model timing is nested inside it.

The first pair used the initial signed test build. The second and third used a follow-up with hashed UID comparison and separate timing workspaces. Every Task succeeded and every app quit cleanly. For pairs two and three the same Agent UID returned, the saved Task UID matched the preceding successful Task and the new Task had a different UID. The first pair predates UID export. A subsequent display fix restores an incomplete-state label on failure. No workspace disks, credentials, prompts from users or raw stdout are included.

## What runs where

The [desktop driver](live_desktop.py) holds an exclusive owner lock, gives the guest four vCPUs and 3 GiB of RAM, restores the verified single base for a new workspace, and reuses that workspace on subsequent launches. It retains disk-backed containerd. The faster volatile cache and the split base are separate [experiments](PROGRESS.md). The state disk is sparse. The guest namespace, keys, OS disk, machine identity and latest accepted record are private to this installation. Changing the packaged profile cannot replace a saved workspace silently. The driver fails closed. A production migration, crash recovery and disk-space management remain open.

The [guest](live_guest.py) provisions an Orka Provider and Agent, submits a core.orka.ai/v1alpha1 Task of type ai with an agentRef and waits for the actual AI worker. Its local provider accepts one bounded completion for that prompt. The Mac makes the inference using [Foundation Models](https://developer.apple.com/documentation/foundationmodels/systemlanguagemodel). No external HTTP listener runs on the Mac. The guest uses a dedicated virtual serial channel with a prompt digest. It cannot choose a remote host or supply credentials for the Mac to use. The proof checks Task → Job → Pod ownership, Succeeded, a stored result reference, the worker digest and exit zero. The UI shows the provider's reply after those checks. This is a one-turn text agent. The lab does not independently read the answer body back from the Orka API. It saves the verified provider reply in the guest and rechecks the Agent and Task when reopening.

**Local use requires no provider account.** Connect Copilot is a separate user action. It uses Bridge's native GitHub CLI account capture and model preflight. With a connected account, the Mac remains selected until the user explicitly picks a Copilot model. The prompt goes to GitHub only for a cloud run. The CLI credential stays on the Mac in the native process for this connection. Disconnect or quit drops it. The CLI remains signed in. Copilot chat support depends on the account and model. The local tests used no real GitHub account or Copilot quota. Live Copilot sign-in and cloud inference are unverified.

This is an isolated Bridge desktop experiment on Clusters. Designer, Home, Send, tools, multi-turn conversations, production kmx ownership and upgrades, Windows and released sign-in parity remain separate work. Earlier desktop instructions apply to [the previous disposable build](https://github.com/robert-cronin/orka-bridge/blob/34b44acbed5083689fedd550ab78e26b896b2e0b/experiments/k3s/DESKTOP.md).

## Final interactive check

The packaged app passed a deep local signature check. A normal launch from the saved copy restored the previous Task and answer. The window reported a 26.59 s cluster time. A different question about the Moon, submitted by clicking **Run agent**, produced a new successful Task and visible response in **4.57 s**, including **1.13 s** for the local model. These are rounded readings from the UI. The interactive run had a different prompt and included manual interaction before submission, so it is separate from the six timed launches.

## Verification

All 2,439 frontend tests, 61 Python tests and 11 desktop binary tests passed. Formatting, lint and Clippy passed. In the full release Rust library run, 737 tests passed, 19 failed and five were ignored. All 19 failures also occurred in the earlier desktop test log. They persisted on a serial rerun. Eighteen exercise Apple backend and session fixtures whose Python launcher exits with code 69 on this host. With the environment cleared as in the tests, the system Python launcher reports an unaccepted Xcode license. The command line tools Python passed a separate file descriptor probe. The remaining initializer test exceeded its 100 ms deadline. The full suite remains open. No license, system setting or test budget was changed.

## Earlier checks and failures

- The direct local model probe initially failed in the restricted build sandbox. A normal local launch succeeded. The first sandboxed Rust build could not create the Swift module cache. A borrow error in the shell was corrected. Two UI checks caught missing disabled and incomplete states. Both were restored and the frontend suite rerun.
- The first guest boot reported 18.181 s from helper launch to verification and 5.495 s to a completed Agent operation, including 1.120 s for the model. The same Agent survived a full reboot. That run reported 26.439 s to verification, 4.514 s to completion and 1.015 s for the model. An additional probe measured 15.465, 5.508 and 1.116 s. Its independent result-body lookup was unavailable. All three used real AI Tasks.
- The packaged driver without a window reached readiness at 16.844 s and 29.662 s on first and second boot. Task times were 5.593 s and 5.435 s including 1.603 s and 1.197 s for the model. Additional live health checks took 122 and 94 ms. These timings have different boundaries from the six desktop measurements.

## Reproduce

Use an Apple silicon Mac with Apple Intelligence enabled, the system model ready, Homebrew Python 3.14, an SDK supporting the included Swift helper, and [Bridge's pinned desktop toolchain](DESKTOP.md). Build the reduced single-base guest with the slim profile in [the preceding experiment](PROGRESS.md). Use its independently verified manifest digest as SLIM_PIN and choose a new directory for AGENT_FILES. The lab expects an exact unbooted proof image and matching packs. This repository does not distribute those binaries.

```sh
python3.14 -B -m unittest discover -s experiments/k3s
python3.14 -B experiments/k3s/live_build.py "$SLIM" "$AGENT_FILES" --debugfs "$DEBUGFS" --pin "$SLIM_PIN"
cd app
npm ci
VITE_BRIDGE_LAB=desktop npm run tauri -- build --config src-tauri/tauri.lab.conf.json --bundles app --no-sign --no-binary-patching -- --locked
cd ..
python3.14 -B experiments/k3s/package_live.py "$BUNDLE" "$AGENT_FILES" "Bridge Agent.app" --pin "$AGENT_PIN"
```

BUNDLE is the app path reported by Tauri. AGENT_PIN is the reviewed digest printed by live_build.py. Normal launch never submits a question automatically. For timing only, launch the packaged executable with `--time-local-example --trial-pair=42` and keep the window visible. A new number creates a separate persistent timing workspace. Quit normally and repeat with the same number to test restoration. The example is restricted to local inference. Timings appear on standard output. Keep the full timing record and include failures.
