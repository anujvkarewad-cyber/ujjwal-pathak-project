// The Tests page reads its audience from the backend roster (routers/test_history.py).
// These tests protect the mentor's two questions:
//   1. "how many students did this test go to?" - the audience chip and the ratio
//   2. "which batch, which group?"             - the batch x group matrix
// The live bug (14-Dec-2026): GST Test 1 was published to Group 1 + Both across every
// batch but reported 77 students, because the roster fell back to the single "group"
// string whose value "All Groups" resolved to the Both bucket.
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';

jest.mock('@/api/tests', () => ({
  fetchTestHistory: jest.fn(),
  fetchTestHistoryGroups: jest.fn(),
  notifyMissingSubmissions: jest.fn(),
}));
jest.mock('@/components/tests/TestAuthoring', () => () => null);

import Tests from './Tests';
import { fetchTestHistory, fetchTestHistoryGroups } from '@/api/tests';

global.IS_REACT_ACT_ENVIRONMENT = true;

let host;
let root;

beforeEach(() => {
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
  fetchTestHistory.mockResolvedValue({ entries: [] });
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  jest.clearAllMocks();
});

const cohort = (batch, bucket, submitted = [], pending = []) => ({
  batch,
  bucket,
  submittedCount: submitted.length,
  pendingCount: pending.length,
  audienceSize: submitted.length + pending.length,
  submitted,
  notSubmitted: pending,
});

const student = (studentId, studentName, scorePct = 80, phone = '') => ({
  studentId, studentName, scorePct, score: scorePct, total: 100, phone,
});

// Exactly the payload the fixed backend sends for GST Test 1.
const GST_GROUP = {
  key: 'MT-GST1',
  testId: 'MT-GST1',
  title: 'GST test 1',
  kind: 'paper-test',
  subject: 'GST',
  testDate: '2026-12-13',
  batch: 'All Batches',
  audienceGroup: 'All Groups',
  audienceBatches: [],
  audienceBuckets: ['Group 1', 'Both'],
  audienceLabel: 'Group 1, Both',
  audienceBatchLabel: 'All Batches',
  audienceGroupUnreadable: false,
  audienceUnreadable: [],
  groupLabels: ['Both', 'Group 1'],
  batchLabels: ['After Result Batch 1', 'After Result Batch 2'],
  knownAudience: true,
  published: true,
  totalStudents: 2,
  audienceSize: 6,
  submitted: [student('UMP1001', 'G1 Student', 80, '9876543210'), student('UMP1006', 'Both Student', 60)],
  notSubmitted: [student('UMP1004', 'Missing One', null, '9812345678')],
  unknownScope: [],
  noAccess: [],
  outsideAudience: [],
  breakdown: [
    cohort('After Result Batch 1', 'Group 1', [student('UMP1001', 'G1 Student')], [student('UMP1003', 'Missing G1', null)]),
    cohort('After Result Batch 1', 'Both', [student('UMP1002', 'Both Student', 60)], []),
    cohort('After Result Batch 2', 'Group 1', [], [student('UMP1004', 'Missing One', null, '9812345678')]),
    cohort('After Result Batch 2', 'Both', [], [student('UMP1005', 'Missing Both', null)]),
  ],
  entryCount: 3,
};

async function renderSubmissions(group) {
  fetchTestHistoryGroups.mockResolvedValue({
    groups: [group],
    scopeSource: 'sheet',
    scopeNote: 'batch + group read from the Students sheet',
  });
  await act(async () => {
    root.render(<Tests />);
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  // open the "Student submissions" tab
  const tab = host.querySelector('[data-testid="tab-submissions"]');
  await act(async () => tab.click());
}

const text = () => host.textContent;

test('audience chip repeats every group the test was published to', async () => {
  await renderSubmissions(GST_GROUP);
  expect(text()).toContain('Group 1 + Both');
  expect(text()).toContain('All Batches');
  expect(text()).toContain('2 of 6 submitted');
  // 77-style regression: the ratio must use the whole audience, not one bucket
  expect(text()).toContain('2/6');  // header ratio = the full audience, not one bucket
});

test('the card lists the shared roster, not just one bucket', async () => {
  await renderSubmissions(GST_GROUP);
  const card = host.querySelector('[data-testid="test-group-MT-GST1"]');
  await act(async () => card.click());
  expect(text()).toContain('1 did not submit');
  expect(text()).toContain('Missing One');
});

test('batch x group matrix has one row per batch and only the published buckets', async () => {
  await renderSubmissions(GST_GROUP);
  const card = host.querySelector('[data-testid="test-group-MT-GST1"]');
  await act(async () => card.click());

  const matrix = host.querySelector('[data-testid="breakdown-MT-GST1"]');
  expect(matrix).not.toBeNull();

  const headers = [...matrix.querySelectorAll('th')].map((th) => th.textContent);
  expect(headers).toEqual(['Batch', 'Group 1', 'Both', 'Total']);

  const rows = [...matrix.querySelectorAll('tbody tr')].map((tr) => tr.textContent);
  expect(rows).toHaveLength(2);
  expect(rows[0]).toContain('After Result Batch 1');
  expect(rows[1]).toContain('After Result Batch 2');
  // No Group 2 column/row anywhere: the test never went to Group 2.
  expect(matrix.textContent).not.toContain('Group 2');
});

test('a matrix cell expands to the students in that cohort', async () => {
  await renderSubmissions(GST_GROUP);
  await act(async () => host.querySelector('[data-testid="test-group-MT-GST1"]').click());

  const cell = host.querySelector('[data-testid="cohort-MT-GST1|After Result Batch 2|Group 1"]');
  expect(cell).not.toBeNull();
  expect(cell.textContent).toContain('0/1');
  await act(async () => cell.click());
  expect(text()).toContain('Missing One');
  expect(text()).toContain('not submitted');
});

test('a single-group test still reads as one group', async () => {
  await renderSubmissions({
    ...GST_GROUP,
    key: 'MT-LAW',
    testId: 'MT-LAW',
    title: 'Other Law full test',
    audienceGroup: 'Group 1',
    audienceBuckets: ['Group 1'],
    audienceLabel: 'Group 1',
    audienceBatches: ['After Result Batch 1'],
    audienceBatchLabel: 'After Result Batch 1',
    breakdown: [cohort('After Result Batch 1', 'Group 1', [], [student('UMP1004', 'Missing One', null)])],
    totalStudents: 0,
    audienceSize: 1,
    submitted: [],
    notSubmitted: [student('UMP1004', 'Missing One', null)],
  });
  const card = host.querySelector('[data-testid="test-group-MT-LAW"]');
  expect(card.textContent).toContain('Group 1');
  expect(card.textContent).not.toContain('Group 1 + Both');
  await act(async () => card.click());
  const matrix = host.querySelector('[data-testid="breakdown-MT-LAW"]');
  const headers = [...matrix.querySelectorAll('th')].map((th) => th.textContent);
  expect(headers).toEqual(['Batch', 'Group 1', 'Total']);
});


test('the contact number sits under the student name and id', async () => {
  await renderSubmissions(GST_GROUP);
  await act(async () => host.querySelector('[data-testid="test-group-MT-GST1"]').click());

  const submittedPhone = host.querySelector('[data-testid="phone-UMP1001"]');
  expect(submittedPhone).not.toBeNull();
  expect(submittedPhone.textContent).toBe('9876543210');
  expect(submittedPhone.getAttribute('href')).toBe('tel:+919876543210');

  // a student who has not submitted still shows the number to call
  const pendingPhone = host.querySelector('[data-testid="phone-UMP1004"]');
  expect(pendingPhone).not.toBeNull();
  expect(pendingPhone.textContent).toBe('9812345678');

  // the number appears under the ID, not inline with the name
  const row = submittedPhone.closest('div').parentElement;
  expect(row.textContent).toContain('UMP1001');
});

test('a student with no contact number renders without a phone line', async () => {
  await renderSubmissions(GST_GROUP);
  await act(async () => host.querySelector('[data-testid="test-group-MT-GST1"]').click());
  // UMP1006 has no phone in the fixture
  expect(host.querySelector('[data-testid="phone-UMP1006"]')).toBeNull();
  expect(host.textContent).toContain('Both Student');
});

test('breakdown cells show the id and number for each student', async () => {
  await renderSubmissions(GST_GROUP);
  await act(async () => host.querySelector('[data-testid="test-group-MT-GST1"]').click());
  const button = host.querySelector('[data-testid="cohort-MT-GST1|After Result Batch 2|Group 1"]');
  await act(async () => button.click());
  const td = button.closest('td');
  expect(td.textContent).toContain('UMP1004');
  expect(td.textContent).toContain('9812345678');
});
