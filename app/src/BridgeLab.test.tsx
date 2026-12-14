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
