import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, test, vi } from 'vitest';
import { BridgeLab } from './BridgeLab';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

test('a pending or failed check cannot trigger another guest operation', () => {
  vi.stubGlobal('requestAnimationFrame', () => 1);
  vi.stubGlobal('cancelAnimationFrame', () => {});
  const request = vi.fn();
  const view = render(<BridgeLab state={{ phase: 'booting' }} title="Starting" request={request} />);
  fireEvent.click(screen.getByRole('button', { name: 'Test wake' }));
  view.rerender(<BridgeLab state={{ phase: 'failed' }} title="Failed" request={request} />);
  fireEvent.click(screen.getByRole('button', { name: 'Check health' }));
  expect(request).not.toHaveBeenCalled();
  expect(screen.queryByText(/passed their live checks/)).toBeNull();
});

test('the live cluster displays actual measurements and issues bounded actions', () => {
  vi.stubGlobal('requestAnimationFrame', () => 1);
  vi.stubGlobal('cancelAnimationFrame', () => {});
  const request = vi.fn();
  render(<BridgeLab state={{ phase: 'ready', cold: 17230, wake: 126, check: 97 }} title="Ready" request={request} />);
  expect(screen.getByText('17.23 s')).toBeTruthy();
  expect(screen.getByText('126 ms')).toBeTruthy();
  expect(screen.getByText('97 ms')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Check health' }));
  fireEvent.click(screen.getByRole('button', { name: 'Test wake' }));
  expect(request.mock.calls).toEqual([['check'], ['wake']]);
});

test('startup shows elapsed time, a retry and the last failed stage', () => {
  vi.stubGlobal('requestAnimationFrame', () => 1);
  vi.stubGlobal('cancelAnimationFrame', () => {});
  const request = vi.fn();
  const view = render(<BridgeLab state={{ phase: 'services', elapsed: 14 }} title="Starting" request={request} />);
  expect(screen.getByText('14 s elapsed')).toBeTruthy();
  view.rerender(<BridgeLab state={{ phase: 'booting', retry: true }} title="Retry" request={request} />);
  expect(screen.getByText(/Trying once more/)).toBeTruthy();
  view.rerender(<BridgeLab state={{ phase: 'timeout', stage: 'services' }} title="Timed out" request={request} />);
  expect(screen.getByText(/Waiting for Orka services/)).toBeTruthy();
  expect(screen.getByText('Incomplete')).toBeTruthy();
  expect(screen.queryByText(/passed their live checks/)).toBeNull();
});

test('running locally needs no sign-in and sends one explicit prompt', () => {
  vi.stubGlobal('requestAnimationFrame', () => 1);
  vi.stubGlobal('cancelAnimationFrame', () => {});
  const request = vi.fn();
  const view = render(<BridgeLab state={{ phase: 'ready', cold: 19000 }} title="Ready" request={request} />);
  fireEvent.change(screen.getByLabelText('Agent prompt'), { target: { value: 'A local request' } });
  fireEvent.click(screen.getByRole('button', { name: 'Run agent' }));
  expect(request.mock.calls).toEqual([['run', 'A local request', 'apple-local']]);
  view.rerender(<BridgeLab state={{ phase: 'running', cold: 19000 }} title="Running" request={request} />);
  fireEvent.click(screen.getByRole('button', { name: 'Running…' }));
  expect(request).toHaveBeenCalledTimes(1);
});

test('a restored answer is labelled and does not rerun or sign in', () => {
  vi.stubGlobal('requestAnimationFrame', () => 1);
  vi.stubGlobal('cancelAnimationFrame', () => {});
  const request = vi.fn();
  const result = { uid: 'old', agent: 'agent', task: 'example', answer: 'Saved answer', prompt: 'question', model: 'apple-local', model_ms: 0, task_ms: 0 };
  render(<BridgeLab state={{ phase: 'ready', history: true, result, resumed: true }} title="Ready" request={request} />);
  expect(screen.getByText('Saved answer')).toBeTruthy();
  expect(screen.getByText(/Previous answer/)).toBeTruthy();
  expect(request).not.toHaveBeenCalled();
});

test('a connected account still defaults to the Mac until a cloud model is selected', () => {
  vi.stubGlobal('requestAnimationFrame', () => 1);
  vi.stubGlobal('cancelAnimationFrame', () => {});
  const request = vi.fn();
  render(<BridgeLab state={{ phase: 'ready', account: 'tester', models: ['listed'] }} title="Ready" request={request} />);
  expect(screen.getByRole('button', { name: 'Run agent' })).toBeTruthy();
  fireEvent.change(screen.getByLabelText('Model'), { target: { value: 'listed' } });
  expect(screen.getByRole('button', { name: 'Run with Copilot' })).toBeTruthy();
  expect(request).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Disconnect tester' }));
  expect(request.mock.calls).toEqual([['disconnect']]);
});
