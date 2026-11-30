import { act, cleanup, renderHook, waitFor } from '@testing-library/react';
import { afterEach, expect, test, vi } from 'vitest';
import type { ChatCommand, ChatResult, ChatSnapshot } from './chat-api';
import { useTurn } from './use-turn';

const first = '10000000-0000-4000-8000-000000000001';
const idle = (documentId: string): ChatSnapshot => ({ documentId, state: 'ready', busy: false, canSend: true, versions: [{ turns: [] }], error: null, denied: null, keptOnCluster: false, readOnly: false });
afterEach(() => { cleanup(); });

test('a block that arrives while a new conversation is on its way stops the send that follows it', async () => {
  let release!: (value: ChatResult) => void;
  const calls: ChatCommand[] = [];
  const call = vi.fn(async (command: ChatCommand, documentId: string): Promise<ChatResult> => {
    calls.push(command);
    if (command === 'agent_chat_new') return new Promise(resolve => { release = resolve; });
    return { ok: true, snapshot: idle(documentId) };
  });
  const view = renderHook(({ blocked }) => useTurn(first, blocked, { call }), { initialProps: { blocked: undefined as string | undefined } });
  await waitFor(() => expect(view.result.current.snapshot).toBeDefined());
  // As Try a task and Create task do: a new conversation, then the message, from one closure.
  const { act: run } = view.result.current;
  let sent: Promise<boolean | undefined> | undefined;
  await act(async () => { sent = run('agent_chat_new').then(ok => ok ? run('agent_chat_send', 'Read the page.') : ok); });
  // An unsaved instructions edit blocks the agent before the reset replies.
  view.rerender({ blocked: 'Save your edit first.' });
  await act(async () => { release({ ok: true, snapshot: idle(first) }); await sent; });
  expect(await sent).toBeUndefined();
  expect(calls).not.toContain('agent_chat_send');
});
