import { useCallback, useEffect, useRef, useState } from 'react';
import { invoke } from '@tauri-apps/api/core';
import { Button } from './components/Button';
import './setup/welcome.css';
import './bridge-agent.css';

export const desktopLab = import.meta.env.VITE_BRIDGE_LAB === 'desktop';
const local = 'apple-local';
const example = 'In one sentence, explain why a bridge has expansion joints.';

type Answer = { task: string; uid: string; agent: string; prompt: string; answer: string; model: string; model_ms: number; task_ms: number };
type State = {
  phase: string; elapsed?: number; retry?: boolean; stage?: string; cold?: number; wake?: number; check?: number;
  result?: Answer; resumed?: boolean; history?: boolean; issue?: string; models?: string[];
  account?: string; run_ms?: number; benchmark?: boolean;
};

const titles: Record<string, string> = {
  starting: 'Preparing the guest…', restoring: 'Opening your workspace…', booting: 'Booting the local VM…',
  images: 'Loading the seven workload images…', services: 'Waiting for Orka services…', verifying: 'Checking the live cluster…',
  retrying: 'Trying again…', timeout: 'Cluster startup timed out', ready: 'Local cluster is ready',
  check: 'Checking cluster health…', wake: 'Testing wake…', stopped: 'Local cluster stopped', failed: 'Cluster unavailable',
  busy: 'Workspace already open', running: 'Starting the agent…', inference: 'Generating an answer…', connecting: 'Checking Copilot access…',
};

export function useBridgeLab() {
  const [state, set] = useState<State>({ phase: 'starting' });
  const seq = useRef(0);
  const applied = useRef(0);
  const request = useCallback(async (action: string, prompt?: string, model?: string) => {
    const id = ++seq.current;
    try {
      const result = await invoke<State>('bridge_lab_status', { action, prompt, model });
      if (id > applied.current) {
        applied.current = id;
        set(previous => JSON.stringify(previous) === JSON.stringify(result) ? previous : result);
      }
    } catch {
      if (id === seq.current) set(previous => action === 'status' ? { phase: 'failed' } : { ...previous, issue: 'request' });
    }
  }, []);
  useEffect(() => {
    if (!desktopLab) return;
    void request('status');
    const poll = setInterval(() => void request('status'), 100);
    return () => clearInterval(poll);
  }, [request]);
  const title = titles[state.phase] ?? titles.failed;
  return { state, request, title };
}

const seconds = (ms?: number) => ms == null ? '—' : (ms / 1000).toFixed(2) + ' s';

export function BridgeLab({ state, request, title }: ReturnType<typeof useBridgeLab>) {
  const [prompt, setPrompt] = useState(example);
  const [choice, select] = useState(local);
  const benchmark = useRef(false);
  const ready = state.phase === 'ready';
  const working = state.phase === 'running' || state.phase === 'inference';
  const failed = !titles[state.phase] || ['failed', 'timeout', 'stopped', 'busy'].includes(state.phase);
  const lastStage = state.stage && titles[state.stage];
  const result = state.result;
  const id = result?.uid;
  const model = state.models?.includes(choice) ? choice : local;
  const tooLong = new TextEncoder().encode(prompt).length > 2048;
  const submit = useCallback(() => void request('run', prompt, model), [model, prompt, request]);
  useEffect(() => {
    let follow = 0;
    const first = requestAnimationFrame(() => {
      follow = requestAnimationFrame(() => {
        void request(ready ? 'painted' : 'visible');
        if (ready && state.benchmark && !benchmark.current) {
          benchmark.current = true;
          void request('run', example, local);
        }
      });
    });
    return () => { if (typeof cancelAnimationFrame === 'function') { cancelAnimationFrame(first); cancelAnimationFrame(follow); } };
  }, [ready, request, state.benchmark]);
  useEffect(() => {
    if (!ready || !id || state.history || state.issue || state.run_ms != null) return;
    let follow = 0;
    const first = requestAnimationFrame(() => {
      follow = requestAnimationFrame(() => void request('answer-painted'));
    });
    return () => { cancelAnimationFrame(first); cancelAnimationFrame(follow); };
  }, [id, ready, request, state.history, state.issue, state.run_ms]);
  return (
    <section className="welcome-screen bridge-agent">
      <div className="art-orca" aria-hidden="true" />
      <p className="welcome-privacy">This Mac · {state.resumed ? 'Saved workspace' : 'Local Kubernetes'}</p>
      <h1 id="page-title" role="status">{ready ? 'Ask your Orka agent' : title}</h1>
      {failed ? <p className="muted" role="alert">{state.phase === 'busy' ? 'Quit the other Bridge Agent window, then reopen this one.' :
        (lastStage ? 'Stopped during “' + lastStage + '”. ' : '') + 'Your saved workspace was left in place. Quit and reopen Bridge Agent to try again.'}</p>
        : state.cold == null && <p className="muted">{state.retry ? 'The first startup failed. Trying once more.' :
          <>Opening Orka and checking the cluster. <span>{state.elapsed ?? 0} s elapsed</span></>}</p>}
      {failed && <div className="welcome-actions"><span>Incomplete</span><Button kind="quiet" disabled>Check health</Button></div>}
      {!failed && <>
        <form className="job-intake" onSubmit={e => { e.preventDefault(); if (ready && prompt.trim() && !tooLong) submit(); }}>
          <textarea aria-label="Agent prompt" rows={2} disabled={working} value={prompt} onChange={e => setPrompt(e.target.value)} />
          <div className="job-intake-actions">
            {state.account ? <select aria-label="Model" value={model} disabled={!ready} onChange={e => select(e.target.value)}>
              <option value={local}>On this Mac</option>
              {state.models?.map(name => <option value={name} key={name}>{name}</option>)}
            </select> : <span className="job-intake-line">Apple · On this Mac</span>}
            <Button kind="primary" type="submit" disabled={!ready || !prompt.trim() || tooLong}>
              {working ? 'Running…' : model === local ? 'Run agent' : 'Run with Copilot'}
            </Button>
          </div>
        </form>
        {tooLong && <p role="alert">Shorten the prompt to 2,048 bytes or less.</p>}
        {state.issue && <p role="alert">{state.issue === 'connect' ? 'Check that GitHub CLI is signed in with Copilot access. Local runs still work.'
          : state.issue === 'model' ? (model === local ? 'Check that Apple Intelligence is enabled and its model has finished downloading.' : 'Copilot could not answer with that model. Try a different model.')
            : 'The run could not be verified. Check the cluster before trying again.'}</p>}
        {result && <article aria-label="Agent answer" className="bridge-answer" aria-live="polite">
          <b>{state.history || working || state.issue ? 'Previous answer' : 'Agent answer'} · {result.model === local ? 'On this Mac' : result.model}</b>
          <p className="muted">{result.prompt}</p><p>{result.answer}</p>
          <span className="job-intake-line">Succeeded · {result.task}</span>
        </article>}
        <ol className="welcome-journey">
          <li><b>Cluster ready</b><span>{seconds(state.cold)}</span></li>
          <li><b>Model time</b><span>{seconds(result?.model_ms || undefined)}</span></li>
          <li><b>Run to answer</b><span>{seconds(state.run_ms)}</span></li>
        </ol>
        <div className="welcome-actions">
          <Button kind="quiet" disabled={!ready} onClick={() => void request('check')}>Check health</Button>
          {state.check != null && <span>{state.check} ms</span>}
          <Button kind="quiet" disabled={!ready} onClick={() => void request('wake')}>Test wake</Button>
          {state.wake != null && <span>{state.wake} ms</span>}
          <Button kind="quiet" disabled={!ready} onClick={() => { select(local); void request(state.account ? 'disconnect' : 'connect'); }}>
            {state.account ? 'Disconnect ' + state.account : 'Connect Copilot'}
          </Button>
        </div>
        <p className="muted bridge-disclosure">{model !== local ? 'Run with Copilot sends this prompt to GitHub. The GitHub credential stays on this Mac.'
          : state.account ? 'Select a Copilot model to use GitHub. Disconnect leaves GitHub CLI signed in.'
          : 'Prompts and results stay in this workspace. Connecting Copilot checks your GitHub CLI account with GitHub.'}</p>
      </>}
      <Button kind="quiet" onClick={() => void invoke('quit_bridge')}>Quit Bridge Agent</Button>
    </section>
  );
}
