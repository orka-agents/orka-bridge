import { clearMocks, mockIPC } from '@tauri-apps/api/mocks';
import { act, cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import TryTask from '../designer/TryTask';
import { SAMPLE_DOCUMENT_ID } from '../designer/agent-api';
import Home from '../home/Home';
import { ConversationHistory, historyPlace } from './ConversationHistory';

const local = historyPlace({ kind: 'thisComputer' });
const remote = historyPlace({ kind: 'cluster', pending: { name: 'Team cluster', key: 'team-key' } });
const answer = 'The saved answer.\n\n```navigator-card\n{"kind":"task","agent":"web-reader","task":"Read a page"}\n```';
const saved = [[{ message: 'Earlier question', answer, finishedAt: 1_700_000_000_000 }]];
const handlers = { onOpenPage: vi.fn(), onOpenAgent: vi.fn(), onAgentCreated: vi.fn() };

beforeEach(() => { vi.stubGlobal('isTauri', true); });
afterEach(() => { cleanup(); clearMocks(); vi.unstubAllGlobals(); });

test('Chat shows saved text while the AI is disconnected, with no proposal actions or live command', async () => {
  const ipc = vi.fn(() => saved);
  mockIPC(ipc);
  const user = userEvent.setup();
  render(<Home active revision={0} gate={{ kind: 'noModel' }} archivePlace={local} {...handlers} />);
  expect(screen.getByRole('heading', { name: 'Connect the AI first' })).toBeTruthy();
  expect(ipc).not.toHaveBeenCalled();
  await user.click(screen.getByRole('button', { name: 'Chat history Read-only' }));
  await user.click(await screen.findByRole('button', { name: /^Conversation · / }));
  const archive = screen.getByRole('button', { name: 'Chat history Read-only' }).closest('details')!;
  expect(within(archive).getByText('Earlier question')).toBeTruthy();
  expect(within(archive).getByText(/The saved answer/)).toBeTruthy();
  expect(within(archive).queryByRole('button', { name: /create task|reconnect|run again/i })).toBeNull();
  expect(ipc.mock.calls).toEqual([['conversation_history_read', { documentId: undefined, place: { kind: 'thisComputer' } }]]);
});

test('blocked Try a task can clear only its saved document and remembered place, and reports a failed clear', async () => {
  let fail = true;
  let groups = saved;
  const ipc = vi.fn((command: string) => {
    if (command === 'conversation_history_read') return groups;
    if (command === 'conversation_history_clear') {
      if (fail) throw Error('disk failed');
      groups = [];
      return null;
    }
    return { documentId: SAMPLE_DOCUMENT_ID, state: 'ready', busy: false, canSend: true, versions: [], error: null, denied: null, keptOnCluster: false, readOnly: false };
  });
  mockIPC(ipc);
  const user = userEvent.setup();
  render(<TryTask documentId={SAMPLE_DOCUMENT_ID} agentName="web-reader" blocked="Connect the AI first." archivePlace={remote} />);
  await user.click(screen.getByRole('button', { name: 'Try a task history Read-only' }));
  await user.click(await screen.findByRole('button', { name: 'Clear history' }));
  await user.click(screen.getByRole('button', { name: 'Keep history' }));
  expect(ipc.mock.calls.map(([command]) => command)).not.toContain('conversation_history_clear');
  await user.click(screen.getByRole('button', { name: 'Clear history' }));
  await user.click(screen.getByRole('button', { name: 'Clear saved turns' }));
  expect((await screen.findByRole('alert')).textContent).toBe('Bridge couldn’t confirm that history was cleared.');
  fail = false;
  await user.click(screen.getByRole('button', { name: 'Clear history' }));
  await user.click(screen.getByRole('button', { name: 'Clear saved turns' }));
  expect(await screen.findByText('No saved turns for this place.')).toBeTruthy();
  const scope = { documentId: SAMPLE_DOCUMENT_ID, place: { kind: 'rememberedCluster', key: 'team-key' } };
  expect(ipc).toHaveBeenCalledWith('conversation_history_read', scope);
  expect(ipc).toHaveBeenCalledWith('conversation_history_clear', scope);
  expect(ipc.mock.calls.every(([command]) => ['agent_chat_status', 'conversation_history_read', 'conversation_history_clear'].includes(command))).toBe(true);
});

test('a delayed history read cannot carry another place’s text into the current place', async () => {
  let resolve!: (value: unknown) => void;
  mockIPC((_command, args) => (args as { place: { kind: string } }).place.kind === 'thisComputer' ? new Promise(done => { resolve = done; }) : []);
  const user = userEvent.setup();
  const view = render(<ConversationHistory place={local} />);
  await user.click(screen.getByRole('button', { name: 'Chat history Read-only' }));
  view.rerender(<ConversationHistory place={remote} />);
  await user.click(screen.getByRole('button', { name: 'Chat history Read-only' }));
  expect(await screen.findByText('No saved turns for this place.')).toBeTruthy();
  await act(async () => { resolve(saved); });
  expect(screen.queryByRole('button', { name: /^Conversation · / })).toBeNull();
  expect(screen.getByText('No saved turns for this place.')).toBeTruthy();
});

test('the save warning is separate from the read-only disclosure and does not invite a resend', () => {
  render(<ConversationHistory place={local} saveFailed />);
  expect(screen.getByRole('alert').textContent).toBe('Bridge couldn’t confirm that a settled turn was saved to history.');
  expect(screen.getAllByRole('button').map(button => button.textContent)).toEqual(['Chat history Read-only']);
});
