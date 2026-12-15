// A test whose window has closed is FINISHED, not gone.
//
// The backend keeps a closed test in the list on purpose: the student is still owed
// the question paper to read and practise after the deadline. For the mentor that
// means the screen must not mix months of finished tests into the live ones — they
// belong in a collapsed section underneath.
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import Tests from './Tests';
import * as testsApi from '@/api/tests';

global.IS_REACT_ACT_ENVIRONMENT = true;

jest.mock('@/api/tests', () => ({
  fetchTestHistory: jest.fn(),
  fetchTestHistoryGroups: jest.fn(),
  notifyMissingSubmissions: jest.fn(),
}));

jest.mock('@/components/tests/TestAuthoring', () => () => <div data-testid="authoring" />);

const student = (studentId, studentName) => ({ studentId, studentName, scorePct: 80 });

const group = (testId, title, isFinished, extras = {}) => ({
  key: testId,
  testId,
  title,
  kind: 'paper-test',
  subject: 'Accounts',
  testDate: isFinished ? '2026-12-01' : '2026-12-14',
  batch: 'After Result Batch 1',
  audienceGroup: 'Group 1',
  audienceBucket: 'Group 1',
  groupLabels: ['Group 1'],
  published: true,
  knownAudience: true,
  totalStudents: 1,
  outsideAudience: [],
  outsideAudienceCount: 0,
  audienceSize: 2,
  submitted: [student('UMP1001', 'Live Student')],
  notSubmitted: [{ studentId: 'UMP1002', studentName: 'Pending Student', groupText: 'Group 1' }],
  unknownScope: [],
  noAccess: [],
  entryCount: 1,
  windowStart: '2026-12-01T09:00',
  windowEnd: isFinished ? '2026-12-01T10:00' : '2026-12-20T10:00',
  isFinished,
  ...extras,
});

let host;
let root;

beforeEach(() => {
  jest.clearAllMocks();
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);

  testsApi.fetchTestHistory.mockResolvedValue({ entries: [] });
  testsApi.fetchTestHistoryGroups.mockResolvedValue({
    groups: [
      group('MT-LIVE', 'Live test', false),
      group('MT-OLD-1', 'Old test one', true),
      group('MT-OLD-2', 'Old test two', true),
    ],
    groupOptions: ['Group 1', 'Group 2', 'Both'],
    scopeSource: 'sheet',
    scopeNote: '',
  });
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

// Promise.allSettled + setState need a real flush, and act() alone does not drain
// chained promise callbacks. Yield to the macrotask queue a few times so the groups
// actually land in state before we assert on the DOM.
const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

const render = async () => {
  await act(async () => {
    root.render(<Tests />);
  });
  for (let i = 0; i < 5; i += 1) {
    await act(async () => { await flush(); });
  }
  // The page opens on authoring; the roster lives behind the submissions tab.
  await act(async () => host.querySelector('[data-testid="tab-submissions"]').click());
  for (let i = 0; i < 5; i += 1) {
    await act(async () => { await flush(); });
  }
};

const byTest = (id) => host.querySelector(`[data-testid="${id}"]`);

test('finished tests sit in their own collapsed section, live ones stay on top', async () => {
  await render();

  // The live test is visible immediately…
  expect(host.textContent).toContain('Live test');
  // …and the finished ones are behind a closed section, not mixed in.
  expect(byTest('finished-tests')).not.toBeNull();
  expect(byTest('toggle-finished').getAttribute('aria-expanded')).toBe('false');
  expect(host.textContent).not.toContain('Old test one');

  const toggle = byTest('toggle-finished');
  expect(toggle.textContent).toContain('Finished');
  expect(toggle.textContent).toContain('2 tests');
  expect(toggle.textContent).toContain('question paper still opens');
});

test('opening the finished section reveals the closed tests', async () => {
  await render();
  await act(async () => byTest('toggle-finished').click());

  expect(byTest('toggle-finished').getAttribute('aria-expanded')).toBe('true');
  expect(host.textContent).toContain('Old test one');
  expect(host.textContent).toContain('Old test two');
  // the live test did not move or disappear
  expect(host.textContent).toContain('Live test');
});

test('a closed test keeps its roster when opened', async () => {
  await render();
  await act(async () => byTest('toggle-finished').click());

  const card = host.querySelector('[data-testid="test-group-MT-OLD-1"]');
  expect(card).not.toBeNull();
  await act(async () => card.click());

  // The mentor can still see who submitted and who owes — a finished window does not
  // erase the roster, it only files it away.
  expect(host.textContent).toContain('Live Student');
  expect(host.textContent).toContain('Pending Student');
});

test('no finished section at all when every test is live', async () => {
  testsApi.fetchTestHistoryGroups.mockResolvedValue({
    groups: [group('MT-LIVE', 'Live test', false)],
    groupOptions: ['Group 1', 'Group 2', 'Both'],
    scopeSource: 'sheet',
    scopeNote: '',
  });
  await render();
  expect(byTest('finished-tests')).toBeNull();
  expect(host.textContent).toContain('Live test');
});

test('when every test is finished the screen says so instead of looking empty', async () => {
  testsApi.fetchTestHistoryGroups.mockResolvedValue({
    groups: [group('MT-OLD-1', 'Old test one', true)],
    groupOptions: ['Group 1', 'Group 2', 'Both'],
    scopeSource: 'sheet',
    scopeNote: '',
  });
  await render();
  expect(host.textContent).toContain('No live test right now');
  expect(byTest('finished-tests')).not.toBeNull();
});

test('a test with no window end is never filed under finished', async () => {
  testsApi.fetchTestHistoryGroups.mockResolvedValue({
    groups: [group('MT-ALWAYS', 'Always open', false, { windowEnd: '' })],
    groupOptions: ['Group 1', 'Group 2', 'Both'],
    scopeSource: 'sheet',
    scopeNote: '',
  });
  await render();
  expect(byTest('finished-tests')).toBeNull();
  expect(host.textContent).toContain('Always open');
});
