import { useCallback, useEffect, useState } from 'react';
import { invoke } from '@tauri-apps/api/core';
import { Button } from './components/Button';
import './setup/welcome.css';

export const desktopLab = import.meta.env.VITE_BRIDGE_LAB === 'desktop';

type State = { phase: string; elapsed?: number; retry?: boolean; stage?: string; cold?: number; wake?: number; check?: number };

const titles: Record<string, string> = {
  starting: 'Preparing the guest…',
  restoring: 'Verifying the guest…',
  booting: 'Booting the local VM…',
  images: 'Loading the seven workload images…',
  services: 'Waiting for Orka services…',
  verifying: 'Checking the live cluster…',
  retrying: 'Starting a fresh guest…',
  timeout: 'Cluster startup timed out',
  ready: 'Local cluster is ready',
  check: 'Checking cluster health…',
  wake: 'Testing wake…',
  stopped: 'Local cluster stopped',
  failed: 'Cluster unavailable',
};

export function useBridgeLab() {
  const [state, set] = useState<State>({ phase: 'starting' });
  const request = useCallback(async (action: string) => {
    try {
      const result = await invoke<State>('bridge_lab_status', { action });
      set(previous => previous.phase === result.phase && previous.elapsed === result.elapsed &&
        previous.retry === result.retry && previous.cold === result.cold && previous.wake === result.wake &&
        previous.check === result.check && previous.stage === result.stage ? previous : result);
    } catch {
      set({ phase: 'failed' });
    }
  }, []);
  useEffect(() => {
    if (!desktopLab) return;
    void request('status');
    const poll = setInterval(() => void request('status'), 150);
    return () => clearInterval(poll);
  }, [request]);
  const title = titles[state.phase] ?? titles.failed;
  return { state, request, title };
}

export function BridgeLab({ state, request, title }: ReturnType<typeof useBridgeLab>) {
  const ready = state.phase === 'ready';
  const failed = !titles[state.phase] || state.phase === 'failed' || state.phase === 'timeout' || state.phase === 'stopped';
  const lastStage = state.stage && titles[state.stage];
  const time = state.cold != null ? (state.cold / 1000).toFixed(2) + ' s'
    : failed ? 'Incomplete' : (state.elapsed ?? 0) + ' s elapsed';
  useEffect(() => {
    const first = requestAnimationFrame(() => {
      requestAnimationFrame(() => void request(ready ? 'painted' : 'visible'));
    });
    return () => cancelAnimationFrame(first);
  }, [ready, request]);
  return (
    <section className="welcome-screen">
      <div className="art-orca" aria-hidden="true" />
      <p className="welcome-privacy">This computer · Bridge Lab</p>
      <h1 id="page-title" role="status">{title}</h1>
      <p className="muted">{failed ? (lastStage ? `Stopped during “${lastStage}”. Quit and reopen Bridge Lab to try again.`
        : 'Quit and reopen Bridge Lab. This build needs Apple silicon and Homebrew Python 3.14.')
        : ready ? 'Orka and Kubernetes passed their live checks. All seven workload images are available.'
          : state.phase === 'wake' ? 'Pausing the guest for one second, then checking it again.'
            : state.phase === 'check' ? 'Checking Orka and Kubernetes again.'
              : state.retry ? 'The first startup failed. Trying once more with a fresh VM.'
                : 'Starting local Kubernetes and Orka. This usually takes about 20 seconds on this Mac.'}</p>
      <ol className="welcome-journey">
        <li><b>Guest startup</b><span>{time}</span></li>
        <li><b>Last health check</b><span>{state.check == null ? '—' : state.check + ' ms'}</span></li>
        <li><b>Last verified wake</b><span>{state.wake == null ? '—' : state.wake + ' ms'}</span></li>
      </ol>
      <div className="welcome-actions">
        <Button kind="primary" disabled={!ready} onClick={() => void request('check')}>Check health</Button>
        <Button disabled={!ready} onClick={() => void request('wake')}>Test wake</Button>
        <Button kind="quiet" onClick={() => void invoke('quit_bridge')}>Quit lab</Button>
      </div>
      <p className="muted">This temporary k3s cluster runs until you quit. AI sign-in and task execution are unavailable in this build.</p>
    </section>
  );
}
