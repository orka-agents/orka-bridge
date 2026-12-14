# Run the Bridge desktop experiment

[Bridge Agent desktop results](AGENT.md) cover the current persistent build, the local model and all six app launches. The measurements and build instructions below describe the earlier lab.

The macOS lab opens the real Tauri and React application with a dedicated app identifier, `ai.orka.bridge.k3slab`. Clusters starts a disposable local Kubernetes guest automatically. The window stays open after the live checks and offers **Check health**, **Test wake** and **Quit lab**. Testing wake pauses the isolated VM for one second. Quitting releases the connection and the launcher shuts down the VM and discards the trial. Reopening creates a new guest. No initialized cluster state is shared.

This is an experimental integration with the Bridge window. The isolated Clusters page replaces the normal setup wizard and keeps the guest separate from the production workspace. Sign-in, task execution, the Bridge readiness journal, upgrades, crash recovery and the Windows backend remain unqualified. Other pages still use the regular workspace contracts. They cannot run jobs against this guest.

## Startup and recovery

The window reports elapsed time while the runner verifies the base, boots the VM, serves the seven archive requests, waits for Orka services and checks the live cluster. Each VM gets 75 seconds from helper launch to live verification. A startup timeout or a failed protocol check discards that temporary guest and retries once. The elapsed timer includes the first attempt and cleanup. The deadline is disabled before handing control to the window. A failed check after startup never silently substitutes another cluster. If both attempts fail, note the stage shown, quit the lab and reopen it. No sign-in or external model calls are needed.

## Build

Use a clean checkout on Apple silicon. Install the repository's pinned Node 26.5.0, npm 11.17.0, Rust 1.98.1 and Apple development tools, plus Homebrew Python 3.14 at `/opt/homebrew/bin/python3.14`. Build the [matching unbooted artifacts](README.md). Set `FILES` to the directory containing `base.spz`, `service.raw` and `worker.raw`. Use the matching reviewed digests and a new output path.

```sh
python3.14 -B -m unittest discover -s experiments/k3s
cd app
npm ci
npm run lint
npm test -- --run
VITE_BRIDGE_LAB=desktop npm run tauri -- build --config src-tauri/tauri.lab.conf.json --bundles app --no-sign --no-binary-patching -- --locked
cd ..
python3.14 -B experiments/k3s/package_desktop.py "app/src-tauri/target/release/bundle/macos/Bridge Lab.app" "$FILES" "./Bridge Lab.app"
open "./Bridge Lab.app"
```

Use the bundle path printed by Tauri if building into an external Cargo target directory. The app packager verifies all three digests, compiles the native helper once, copies the trusted sources, applies an ad hoc local signature and verifies the result. Filesystem metadata can change a rebuilt base digest. Review and update the corresponding pin in an independent build. This procedure provides no release signature, notarization, content delivery or production upgrade guarantees.

## Measurement

Run `"Bridge Lab.app/Contents/MacOS/orka-bridge"` from the containing directory to read the timing lines. Use one app instance at a time. The main process measures elapsed milliseconds from entering Rust main to a React report after two animation frames. The first report records the Clusters view. The second records the view after a successful live challenge. This approximates rendering and excludes system launch work before main. It does not measure physical display scan-out. The inner guest timer starts before local staging in the packaged Python runner. Explicit wake and health timings are separate from startup.

Use matched app builds and identical hardware. Run one guest at a time and quit between launches. Retain the failures, run order and clock boundaries. Cold launch includes hashing, sparse restore, startup and image checks. The artifacts are local. Keep network replay, real network transfer and task capability as separate metrics.
