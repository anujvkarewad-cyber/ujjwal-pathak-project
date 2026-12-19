import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import Tests from './Tests';
import { fetchTestHistory, fetchTestHistoryGroups } from '@/api/tests';

jest.mock('@/api/tests', () => ({
  fetchTestHistory: jest.fn(),
  fetchTestHistoryGroups: jest.fn(),
  notifyMissingSubmissions: jest.fn(),
}));

jest.mock('@/components/tests/TestAuthoring', () => () => <div>Test authoring</div>);

let root;
let container;

const deferred = () => {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
};

const flush = async () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });

beforeEach(() => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  fetchTestHistory.mockReset();
  fetchTestHistoryGroups.mockReset();
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

test('renders student attempts without waiting for the slower audience roster request', async () => {
  const groups = deferred();
  fetchTestHistory.mockResolvedValue({ entries: [{
    id: 'entry-1', entryId: 'entry-1', studentId: 'STU-1', studentName: 'Asha Patil',
    title: 'Unit Test', kind: 'mcq-test', score: 8, total: 10, at: '2026-12-01T10:00:00Z',
  }] });
  fetchTestHistoryGroups.mockReturnValue(groups.promise);

  await act(async () => root.render(<Tests />));
  await act(async () => container.querySelector('[data-testid="tab-submissions"]').click());
  await flush();
  await act(async () => container.querySelector('[data-testid="mode-flat"]').click());

  expect(container.textContent).toContain('Asha Patil');
  expect(container.textContent).toContain('Unit Test');
  expect(container.textContent).not.toContain('No test submissions yet.');

  await act(async () => groups.resolve({ groups: [] }));
});

test('forces Flat list when roster loading fails so filtered attempts remain visible', async () => {
  fetchTestHistory.mockResolvedValue({ entries: [{
    id: 'paper-1', entryId: 'paper-1', studentId: 'STU-2', studentName: 'Ravi Kulkarni',
    title: 'Paper Test', kind: 'paper-test', score: 72, total: 100, at: '2026-12-02T10:00:00Z',
  }] });
  fetchTestHistoryGroups.mockRejectedValue(new Error('Submission rosters is taking too long.'));

  await act(async () => root.render(<Tests />));
  await act(async () => container.querySelector('[data-testid="tab-submissions"]').click());
  await flush();

  const paperFilter = [...container.querySelectorAll('button')].find((button) => button.textContent.trim() === 'Paper tests');
  await act(async () => paperFilter.click());
  await flush();

  expect(container.querySelector('[data-testid="mode-flat"]')?.className).toContain('bg-slate-900');
  expect(container.querySelector('[data-testid="mode-byTest"]')?.disabled).toBe(true);
  expect(container.textContent).toContain('Ravi Kulkarni');
  expect(container.textContent).toContain('Paper Test');
  expect(container.textContent).toContain('Submission rosters is taking too long.');
});
