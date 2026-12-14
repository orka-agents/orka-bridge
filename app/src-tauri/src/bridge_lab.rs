use bridge_engine::{
    copilot_preflight::{fetch_from, Limits, HEADERS, MODELS_URL},
    runtime::credentials::{capture_stored_github_token, CapturedGithubToken},
};
use serde::{Deserialize, Serialize};
use serde_json::json;
use std::time::Duration;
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
    resumed: bool,
    result: Option<Answer>,
    issue: Option<String>,
    models: Vec<String>,
    account: Option<String>,
    run_ms: Option<u64>,
    history: bool,
    benchmark: bool,
}

#[derive(Clone, Serialize, Deserialize)]
struct Answer {
    task: String,
    answer: String,
    prompt: String,
    model: String,
    model_ms: u64,
    task_ms: u64,
    uid: String,
    agent: String,
}

#[derive(Default)]
pub struct Session {
    status: Status,
    input: Option<ChildStdin>,
    origin: Option<Instant>,
    visible: bool,
    painted: bool,
    run_at: Option<Instant>,
    timing: bool,
    credential: Option<Arc<CapturedGithubToken>>,
    question: Option<(String, String)>,
    waiter: Option<std::thread::JoinHandle<()>>,
}

pub type Lab = Arc<Mutex<Session>>;

pub fn start(root: &Path, data: &Path, origin: Instant) -> Lab {
    let state = Lab::default();
    if let Ok(mut guard) = state.lock() {
        guard.status.phase = "failed".into();
    }
    let Ok(pin) = std::fs::read_to_string(root.join("lab/pin")) else {
        return state;
    };
    let benchmark = std::env::args().any(|arg| arg == "--time-local-example");
    let workspace = std::env::args()
        .filter_map(|arg| arg.strip_prefix("--trial-pair=")?.parse::<u16>().ok())
        .find(|_| benchmark)
        .map(|number| format!("agent-timing-{number}"))
        .unwrap_or_else(|| "guest-v1".into());
    let Ok(mut child) = Command::new("/opt/homebrew/bin/python3.14")
        .args(["-I", "-B", "-u"])
        .arg(root.join("lab/live_desktop.py"))
        .arg(data.join(workspace))
        .arg(pin.trim())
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
        guard.status.benchmark = benchmark;
        guard.timing = benchmark;
        guard.status.phase = "starting".into();
    }
    let handle = state.clone();
    let waiter = std::thread::spawn(move || {
        if let Some(out) = child.stdout.take() {
            for line in BufReader::new(out).lines().map_while(Result::ok) {
                if line == "agent {\"event\":\"copilot\"}" {
                    let pending = handle.lock().ok().and_then(|mut guard| {
                        if guard.status.phase != "inference" {
                            return None;
                        }
                        Some((guard.credential.clone()?, guard.question.take()?))
                    });
                    let answer = if let Some((token, (model, prompt))) = pending {
                        tauri::async_runtime::block_on(complete(&token, &model, &prompt))
                            .unwrap_or_default()
                    } else {
                        String::new()
                    };
                    if let Ok(mut guard) = handle.lock() {
                        if let Some(input) = guard.input.as_mut() {
                            let _ = writeln!(input, "{}", json!({"answer":answer}));
                        }
                    }
                } else if let Ok(mut guard) = handle.lock() {
                    if let Some(message) = line.strip_prefix("agent ") {
                        guard.event(message);
                    } else {
                        guard.record(&line);
                    }
                }
            }
        }
        let success = child.wait().is_ok_and(|exit| exit.success());
        if let Ok(mut guard) = handle.lock() {
            guard.input = None;
            if !matches!(guard.status.phase.as_str(), "timeout" | "busy") {
                guard.status.phase = if success { "stopped" } else { "failed" }.into();
            }
        }
    });
    if let Ok(mut guard) = state.lock() {
        guard.waiter = Some(waiter);
    }
    state
}

impl Session {
    fn event(&mut self, message: &str) {
        let Ok(data) = serde_json::from_str::<serde_json::Value>(message) else {
            return;
        };
        match data["event"].as_str() {
            Some("workspace") => self.status.resumed = data["resumed"] == true,
            Some("inference") if self.status.phase == "running" => {
                self.status.phase = "inference".into()
            }
            Some("error") => {
                self.question = None;
                self.run_at = None;
                self.status.phase = "ready".into();
                self.status.issue = Some(
                    if data["reason"] == "model" {
                        "model"
                    } else {
                        "task"
                    }
                    .into(),
                );
            }
            Some(kind @ ("history" | "done")) => {
                let kind = kind.to_string();
                let history = kind == "history";
                let Ok(answer) = serde_json::from_value::<Answer>(data) else {
                    return;
                };
                if self.timing {
                    use sha2::{Digest, Sha256};
                    let agent = Sha256::digest(answer.agent.as_bytes());
                    let task = Sha256::digest(answer.uid.as_bytes());
                    let _ = writeln!(
                        std::io::stdout(),
                        "bridge-lab evidence {} {:x} {:x}",
                        kind,
                        agent,
                        task
                    );
                }
                self.status.history = history;
                if !self.status.history {
                    self.question = None;
                    self.status.phase = "ready".into();
                }
                self.status.result = Some(answer);
            }
            _ => (),
        }
    }

    pub fn run(&mut self, prompt: String, model: String) -> Result<Status, ()> {
        if self.status.phase != "ready"
            || prompt.trim().is_empty()
            || prompt.len() > 2048
            || (model != "apple-local"
                && (self.credential.is_none() || !self.status.models.contains(&model)))
        {
            return Err(());
        }
        let mut prompt = prompt;
        if self.status.benchmark {
            if model != "apple-local" {
                return Err(());
            }
            self.status.benchmark = false;
            prompt = "In one sentence, explain why a bridge has expansion joints.".into();
        }
        let started = Instant::now();
        writeln!(
            self.input.as_mut().ok_or(())?,
            "{}",
            json!({"model":model,"prompt":prompt})
        )
        .map_err(|_| ())?;
        if model != "apple-local" {
            self.question = Some((model, prompt));
        }
        self.status.phase = "running".into();
        self.status.run_ms = None;
        self.status.issue = None;
        self.run_at = Some(started);
        Ok(self.status.clone())
    }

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
            "timeout" | "failed" | "busy" => {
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
            "disconnect" if self.status.phase == "ready" => {
                self.credential = None;
                self.status.models.clear();
                self.status.account = None;
                self.status.issue = None;
            }
            "answer-painted" if self.status.phase == "ready" && !self.status.history => {
                if let (Some(start), Some(origin), Some(entry)) =
                    (self.run_at.take(), self.origin, self.status.result.as_ref())
                {
                    let ms = start.elapsed().as_millis() as u64;
                    self.status.run_ms = Some(ms);
                    let _ = writeln!(
                        std::io::stdout(),
                        "bridge-lab answer {} run {} task {} model {} resumed {}",
                        origin.elapsed().as_millis(),
                        ms,
                        entry.task_ms,
                        entry.model_ms,
                        self.status.resumed
                    );
                }
            }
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

pub fn stop(lab: &Lab) {
    let waiter = lab.lock().ok().and_then(|mut guard| {
        guard.credential = None;
        guard.input.take();
        guard.waiter.take()
    });
    if let Some(thread) = waiter {
        let _ = thread.join();
    }
}

pub async fn connect(lab: Lab) -> Result<Status, ()> {
    {
        let mut state = lab.lock().map_err(|_| ())?;
        if state.status.phase != "ready" || state.credential.is_some() || state.status.benchmark {
            return Err(());
        }
        state.status.phase = "connecting".into();
        state.status.issue = None;
    }
    let connection = async {
        let captured = capture_stored_github_token().await.ok()?;
        let account = captured.account()?.to_string();
        let catalog = fetch_from(MODELS_URL, captured.as_bytes(), Limits::NETWORK)
            .await
            .ok()?;
        let models = catalog
            .models()
            .into_iter()
            .map(|m| m.id)
            .filter(|id| id != "apple-local")
            .collect::<Vec<_>>();
        if models.is_empty() {
            return None;
        }
        Some((captured, account, models))
    }
    .await;
    let mut state = lab.lock().map_err(|_| ())?;
    if state.status.phase != "connecting" {
        return Err(());
    }
    state.status.phase = "ready".into();
    if let Some((captured, account, models)) = connection {
        state.credential = Some(Arc::new(captured));
        state.status.models = models;
        state.status.account = Some(account);
    } else {
        state.status.issue = Some("connect".into());
    }
    Ok(state.status.clone())
}

async fn complete(credential: &CapturedGithubToken, model: &str, prompt: &str) -> Option<String> {
    let client = reqwest::Client::builder()
        .https_only(true)
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .retry(reqwest::retry::never())
        .connect_timeout(Duration::from_secs(8))
        .timeout(Duration::from_secs(45))
        .build()
        .ok()?;
    let mut request = client
        .post("https://api.githubcopilot.com/chat/completions")
        .bearer_auth(std::str::from_utf8(credential.as_bytes()).ok()?)
        .header("content-type", "application/json");
    for (key, value) in HEADERS {
        request = request.header(key, value);
    }
    let payload =
        json!({"model":model,"messages":[{"role":"user","content":prompt}],"stream":false});
    let mut reply = request.body(payload.to_string()).send().await.ok()?;
    if !reply.status().is_success() {
        return None;
    }
    let mut buf = Vec::new();
    while let Some(chunk) = reply.chunk().await.ok()? {
        if buf.len() + chunk.len() > 256 * 1024 {
            return None;
        }
        buf.extend_from_slice(&chunk);
    }
    let response = serde_json::from_slice::<serde_json::Value>(&buf).ok()?;
    let text = response["choices"][0]["message"]["content"].as_str()?;
    if text.len() > 16384 || text.trim().is_empty() {
        return None;
    }
    Some(text.to_owned())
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

    #[test]
    fn unbound_models_and_empty_prompts_stay_local() {
        let mut session = Session::default();
        session.record("lab ready 1");
        assert!(session.run("hi".into(), "unlisted".into()).is_err());
        assert!(session.run(" ".into(), "apple-local".into()).is_err());
        assert!(session.run("🌉".repeat(513), "apple-local".into()).is_err());
        assert_eq!(session.status.phase, "ready");
        assert!(session.question.is_none());
    }

    #[test]
    fn restored_answers_do_not_complete_a_new_run() {
        let mut session = Session::default();
        session.event(r#"{"event":"history","answer":"last","task":"work","prompt":"hello","model":"apple-local","uid":"one","agent":"two","model_ms":0,"task_ms":0}"#);
        session.event(r#"{"event":"workspace","resumed":true}"#);
        session.record("lab ready 120");
        assert!(session.status.resumed && session.status.history);
        assert!(session.request("answer-painted").is_err());
        assert_eq!(session.status.result.unwrap().answer, "last");
    }

    #[test]
    fn a_failed_task_is_never_presented_as_a_fresh_answer() {
        let mut session = Session::default();
        session.record("lab ready 120");
        session.status.phase = "running".into();
        session.event(r#"{"event":"inference"}"#);
        assert_eq!(session.status.phase, "inference");
        assert!(session.request("wake").is_err());
        session.event(r#"{"event":"error","reason":"task"}"#);
        assert_eq!(session.status.phase, "ready");
        assert!(session.status.result.is_none());
        assert_eq!(session.status.issue.as_deref(), Some("task"));
    }
}
