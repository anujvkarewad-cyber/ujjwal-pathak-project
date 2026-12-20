import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import Tests from './Tests';
import { fetchTestHistory, fetchTestHistoryGroups } from '@/api/tests';
import { listMentorTests } from '@/api/mentorTestsAdmin';

jest.mock('@/api/tests', () => ({
  fetchTestHistory: jest.fn(),
  fetchTestHistoryGroups: jest.fn(),
  notifyMissingSubmissions: jest.fn(),
}));

jest.mock('@/api/mentorTestsAdmin', () => ({ listMentorTests: jest.fn() }));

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
  listMentorTests.mockReset().mockResolvedValue({ items: [] });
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

test('keeps submissions visible by test when the roster request fails', async () => {
  fetchTestHistory.mockResolvedValue({ entries: [{
    id: 'paper-1', entryId: 'paper-1', testId: 'legacy-paper-id', studentId: 'STU-2', studentName: 'Ravi Kulkarni',
    title: 'Paper Test', kind: 'paper-test', subject: 'Audit', batch: 'Before Result Batch 2', score: 72, total: 100, at: '2026-12-02T10:00:00Z',
  }] });
  fetchTestHistoryGroups.mockRejectedValue(new Error('Submission rosters is taking too long.'));
  listMentorTests.mockResolvedValue({ items: [{
    testId: 'paper-id', title: 'Paper Test', kind: 'paper-test', subject: 'Audit',
    batch: 'Before Result Batch 2', group: 'Group 2', groups: ['Group 2'], batches: ['Before Result Batch 2'], published: true,
  }] });

  await act(async () => root.render(<Tests />));
  await act(async () => container.querySelector('[data-testid="tab-submissions"]').click());
  await flush();

  const paperFilter = [...container.querySelectorAll('button')].find((button) => button.textContent.trim() === 'Paper tests');
  await act(async () => paperFilter.click());
  await flush();

  expect(container.querySelector('[data-testid="mode-byTest"]')?.className).toContain('bg-slate-900');
  expect(container.querySelector('[data-testid="mode-byTest"]')?.disabled).toBe(false);
  const group = container.querySelector('[data-testid^="test-group-"]');
  expect(group).not.toBeNull();
  expect(group.textContent).toContain('Paper Test');
  expect(group.textContent).toContain('Group 2');
  expect(group.textContent).toContain('Before Result Batch 2');
  expect(group.textContent).toContain('roster unavailable');
  expect(group.textContent).not.toContain('audience unknown');
  await act(async () => group.click());
  expect(container.textContent).toContain('Ravi Kulkarni');
  expect(container.textContent).toContain('Submitted attempts are shown above; missing students are not guessed.');
});

test('shows uploaded answer sheets as submitted with marks pending, not as missing', async () => {
  fetchTestHistory.mockResolvedValue({ entries: [] });
  fetchTestHistoryGroups.mockResolvedValue({ groups: [{
    key: 'MT-UPLOADED', testId: 'MT-UPLOADED', title: 'Paper upload only', kind: 'paper-test',
    knownAudience: true, audienceSize: 2, totalStudents: 1, submitted: [{
      studentId: 'STU-UPLOADED', studentName: 'Asha Patil', attempts: 0,
      lastAt: '2026-12-19T10:00:00Z', answerUploadedAt: '2026-12-19T10:00:00Z',
      answerSheetUrl: '/api/student-tests/answer-sheet/AS-UPLOADED', uploadOnly: true,
    }], notSubmitted: [{ studentId: 'STU-MISSING', studentName: 'Ravi', groupText: 'Group 1' }],
    unknownScope: [], outsideAudience: [], noAccess: [],
  }] });

  await act(async () => root.render(<Tests />));
  await act(async () => container.querySelector('[data-testid="tab-submissions"]').click());
  await flush();
  const card = container.querySelector('[data-testid="test-group-MT-UPLOADED"]');
  await act(async () => card.click());

  expect(container.textContent).toContain('Answer sheet received · marks pending');
  expect(container.querySelector('[data-testid="answer-sheet-STU-UPLOADED"]')).not.toBeNull();
  expect(container.textContent).toContain('Still missing · 1');
  expect(container.textContent).toContain('Ravi');
});

test('shows stored answer PDFs on the mentor roster', async () => {
  fetchTestHistory.mockResolvedValue({ entries: [] });
  fetchTestHistoryGroups.mockResolvedValue({ groups: [{
    key: 'MT-PDF', testId: 'MT-PDF', title: 'Paper with PDF', kind: 'paper-test',
    knownAudience: true, audienceSize: 1, totalStudents: 1, submitted: [{
      studentId: 'STU-PDF', studentName: 'Asha Patil', attempts: 1,
      answerSheetUrl: '/api/student-tests/answer-sheet/AS-PDF-001',
    }], notSubmitted: [], unknownScope: [], outsideAudience: [], noAccess: [],
  }] });

  await act(async () => root.render(<Tests />));
  await act(async () => container.querySelector('[data-testid="tab-submissions"]').click());
  await flush();
  const card = container.querySelector('[data-testid="test-group-MT-PDF"]');
  await act(async () => card.click());

  expect(container.querySelector('[data-testid="answer-sheet-STU-PDF"]')?.textContent).toContain('View answer PDF');
});

test('keeps window-closed tests in the finished section when the roster endpoint fails', async () => {
  fetchTestHistory.mockResolvedValue({ entries: [{
    id: 'entry-old', entryId: 'entry-old', testId: 'MT-OLD', studentId: 'STU-OLD',
    studentName: 'Old Student', title: 'Closed paper', kind: 'paper-test', at: '2026-01-02T10:00:00Z',
  }] });
  fetchTestHistoryGroups.mockRejectedValue(new Error('roster request failed'));
  listMentorTests.mockResolvedValue({ items: [{
    testId: 'MT-OLD', title: 'Closed paper', kind: 'paper-test', published: true,
    window_end: '2026-01-01T10:00:00Z',
  }] });

  await act(async () => root.render(<Tests />));
  await act(async () => container.querySelector('[data-testid="tab-submissions"]').click());
  await flush();
  const finished = container.querySelector('[data-testid="toggle-finished"]');
  expect(finished).not.toBeNull();
  expect(finished.textContent).toContain('1 test');
  expect(container.querySelector('[data-testid="test-group-MT-OLD"]')).toBeNull();
  await act(async () => finished.click());
  expect(container.textContent).toContain('Closed paper');
});

test('shows published window-closed tests with no submissions in the fallback archive', async () => {
  fetchTestHistory.mockResolvedValue({ entries: [] });
  fetchTestHistoryGroups.mockRejectedValue(new Error('roster request failed'));
  listMentorTests.mockResolvedValue({ items: [{
    testId: 'MT-CLOSED-EMPTY', title: 'Closed with no attempts', kind: 'paper-test', published: true,
    window_end: '2026-01-01T10:00:00Z',
  }] });

  await act(async () => root.render(<Tests />));
  await act(async () => container.querySelector('[data-testid="tab-submissions"]').click());
  await flush();

  const finished = container.querySelector('[data-testid="toggle-finished"]');
  expect(finished).not.toBeNull();
  expect(finished.textContent).toContain('1 test');
  await act(async () => finished.click());
  expect(container.textContent).toContain('Closed with no attempts');
});

test('restores published audience label when a successful roster response raced test metadata', async () => {
  fetchTestHistory.mockResolvedValue({ entries: [] });
  fetchTestHistoryGroups.mockResolvedValue({ groups: [{
    key: 'legacy-paper-id', testId: 'legacy-paper-id', title: 'Paper Test', kind: 'paper-test',
    subject: 'Audit', batch: '', knownAudience: false, audienceSize: 0, totalStudents: 1,
    submitted: [{ studentId: 'STU-2', studentName: 'Ravi Kulkarni', batch: '', attempts: 1 }],
    notSubmitted: [], unknownScope: [],
  }] });
  listMentorTests.mockResolvedValue({ items: [{
    testId: 'canonical-paper-id', title: 'Paper Test', kind: 'paper-test', subject: 'Audit',
    batch: 'Before Result Batch 2', group: 'Group 2', published: true,
  }] });

  await act(async () => root.render(<Tests />));
  await act(async () => container.querySelector('[data-testid="tab-submissions"]').click());
  await flush();

  const card = container.querySelector('[data-testid^="test-group-"]');
  expect(card).not.toBeNull();
  expect(card.textContent).toContain('Group 2');
  expect(card.textContent).toContain('Before Result Batch 2');
  expect(card.textContent).toContain('roster unavailable');
  expect(card.textContent).not.toContain('audience unknown');
  expect(card.textContent).not.toContain('did not submit');
});
