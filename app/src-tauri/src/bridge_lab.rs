use serde::Serialize;
use std::{
    io::{BufRead, BufReader, Write},
    path::Path,
    process::{ChildStdin, Command, Stdio},
    sync::{Arc, Mutex},
    time::Instant,
};

#[derive(Clone, Serialize, Default)]
pub struct Status {
    phase: String,
    cold: Option<u64>,
    elapsed: u64,
    retry: bool,
    stage: String,
    wake: Option<u64>,
    check: Option<u64>,
}

#[derive(Default)]
pub struct Session {
    status: Status,
    input: Option<ChildStdin>,
    origin: Option<Instant>,
    visible: bool,
    painted: bool,
}

pub type Lab = Arc<Mutex<Session>>;

pub fn start(root: &Path, origin: Instant) -> Lab {
    let state = Lab::default();
    let Ok(mut child) = Command::new("/opt/homebrew/bin/python3.14")
        .args(["-I", "-B", "-u"])
        .arg(root.join("lab/desktop.py"))
        .current_dir(root)
        .env_clear()
        .env("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
    else {
        return state;
    };
    if let Ok(mut guard) = state.lock() {
        guard.input = child.stdin.take();
        guard.origin = Some(origin);
        guard.status.phase = "starting".into();
    }
    let handle = state.clone();
    std::thread::spawn(move || {
        if let Some(out) = child.stdout.take() {
            for line in BufReader::new(out).lines().map_while(Result::ok) {
                if let Ok(mut guard) = handle.lock() {
                    guard.record(&line);
                }
            }
        }
        let success = child.wait().is_ok_and(|exit| exit.success());
        if let Ok(mut guard) = handle.lock() {
            guard.input = None;
            if guard.status.phase != "timeout" {
                guard.status.phase = if success { "stopped" } else { "failed" }.into();
            }
        }
    });
    state
}

impl Session {
    fn record(&mut self, line: &str) {
        let parts: Vec<_> = line.split_ascii_whitespace().collect();
        let ["lab", label, number] = parts.as_slice() else {
            return;
        };
        let Ok(ms) = number.parse::<u64>() else {
            return;
        };
        match *label {
            "restoring" | "booting" | "images" | "services" | "verifying"
                if self.status.cold.is_none() =>
            {
                self.status.phase = (*label).into();
                self.status.stage = (*label).into();
            }
            "retrying" => {
                self.status.retry = true;
                self.status.phase = "retrying".into();
            }
            "timeout" | "failed" => {
                self.status.phase = (*label).into();
                return;
            }
            "ready" => self.status.cold = Some(ms),
            "checked" => self.status.check = Some(ms),
            "woke" => self.status.wake = Some(ms),
            _ => return,
        }
        if self.status.cold.is_some() {
            self.status.phase = "ready".into();
        }
    }

    pub fn request(&mut self, action: &str) -> Result<Status, ()> {
        match action {
            "status" => (),
            "visible" | "painted" => {
                if let Some(origin) = self.origin {
                    if !self.visible {
                        self.visible = true;
                        let _ = writeln!(
                            std::io::stdout(),
                            "bridge-lab visible {}",
                            origin.elapsed().as_millis()
                        );
                    }
                    if action == "painted" && self.status.phase == "ready" && !self.painted {
                        self.painted = true;
                        let _ = writeln!(
                            std::io::stdout(),
                            "bridge-lab painted {} guest {}",
                            origin.elapsed().as_millis(),
                            self.status.cold.unwrap_or_default()
                        );
                    }
                }
            }
            "check" | "wake" if self.status.phase == "ready" => {
                writeln!(self.input.as_mut().ok_or(())?, "{action}").map_err(|_| ())?;
                self.status.phase = action.into();
            }
            _ => return Err(()),
        }
        if self.status.cold.is_none() {
            self.status.elapsed = self.origin.map_or(0, |origin| origin.elapsed().as_secs());
        }
        Ok(self.status.clone())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn retries_preserve_the_failed_stage_without_granting_access() {
        let mut session = Session::default();
        for phase in [
            "booting",
            "images",
            "services",
            "retrying",
            "booting",
            "verifying",
            "timeout",
        ] {
            session.record(&format!("lab {phase} 0"));
            assert!(session.request("check").is_err());
        }
        let status = session.request("status").unwrap();
        assert!(status.retry);
        assert_eq!(status.stage, "verifying");
        assert_eq!(status.phase, "timeout");
        assert!(status.cold.is_none());
    }

    #[test]
    fn only_verified_milestones_can_show_ready() {
        let mut session = Session::default();
        for line in [
            "lab booting 0",
            "lab woke 90",
            "lab ready bad",
            "verified seconds 0.04",
            "lab ready 17 unexpected",
        ] {
            session.record(line);
        }
        assert_eq!(session.status.phase, "booting");
        assert!(session.request("wake").is_err());
        session.record("lab ready 17230");
        session.record("lab woke 120");
        assert_eq!(session.status.phase, "ready");
        assert_eq!(session.status.cold, Some(17230));
        assert_eq!(session.status.wake, Some(120));
        assert!(session.request("invalid").is_err());
    }
}
