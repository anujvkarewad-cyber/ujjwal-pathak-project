import React, { act } from 'react';
import { createRoot } from 'react-dom/client';

jest.mock('@/api/hooks', () => ({
  useStudentTrackerHistory: jest.fn(),
  useStudentSolvedHistory: jest.fn(),
}));

jest.mock('@/api/tests', () => ({
  openTestAnswerSheet: jest.fn(),
}));

import { useStudentSolvedHistory, useStudentTrackerHistory } from '@/api/hooks';
import { openTestAnswerSheet } from '@/api/tests';
import StudentTrackerHistory from './StudentTrackerHistory';
import StudentTestsSummary from './StudentTestsSummary';
import StudentSolvedSummary from './StudentSolvedSummary';

global.IS_REACT_ACT_ENVIRONMENT = true;

let host;
let root;

beforeEach(() => {
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
  openTestAnswerSheet.mockResolvedValue(undefined);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

const infiniteResult = (items, overrides = {}) => ({
  data: { pages: [{ items }] },
  isLoading: false,
  isError: false,
  error: null,
  hasNextPage: false,
  isFetchingNextPage: false,
  fetchNextPage: jest.fn(),
  refetch: jest.fn(),
  ...overrides,
});

test('tracker section shows date-wise status, proof preview/link, filters and load more', async () => {
  const fetchNextPage = jest.fn();
  useStudentTrackerHistory.mockReturnValue(infiniteResult([
    {
      date: '2026-12-09',
      status: 'present',
      hours: 5.5,
      subjects: 'DT, GST',
      submissionTime: '09 Dec, 10:30 am',
      proofUrl: '/api/proof-file?fileId=trackerFile123',
      mentorProofUrl: 'https://drive.google.com/file/d/trackerFile123/view',
      solvedQuestions: { DT: { count: 12 } },
    },
    { date: '2026-12-08', status: 'missed', hours: 0 },
    { date: '2026-12-07', status: 'leave', hours: 0, attendanceReason: 'Family function' },
  ], { hasNextPage: true, fetchNextPage }));

  await act(async () => root.render(<StudentTrackerHistory studentId="UMP9001" />));
  expect(useStudentTrackerHistory).toHaveBeenCalledWith('UMP9001');
  expect(host.querySelector('[data-testid="tracker-entry-2026-12-09"]').textContent).toContain('Submitted');
  expect(host.querySelector('[data-testid="tracker-entry-2026-12-09"]').textContent).toContain('5.5h');
  expect(host.querySelector('[data-testid="tracker-entry-2026-12-09"]').textContent).toContain('DT: 12');
  const proof = host.querySelector('[data-testid="tracker-entry-2026-12-09"] [data-testid="tracker-proof-link"]');
  expect(proof.getAttribute('href')).toBe('https://drive.google.com/file/d/trackerFile123/view');
  expect(proof.querySelector('img').getAttribute('src')).toContain('drive.google.com/thumbnail?id=trackerFile123');

  await act(async () => host.querySelector('[data-testid="tracker-filter-missed"]').click());
  expect(host.querySelector('[data-testid="tracker-entry-2026-12-09"]')).toBeNull();
  expect(host.querySelector('[data-testid="tracker-entry-2026-12-08"]')).not.toBeNull();

  await act(async () => host.querySelector('[data-testid="tracker-load-more"]').click());
  expect(fetchNextPage).toHaveBeenCalledTimes(1);
});

test('tests section separates given and pending tests and opens a protected answer sheet', async () => {
  const tests = {
    given: [{
      key: 'TST-GIVEN',
      testId: 'TST-GIVEN',
      title: 'DT MCQ',
      kind: 'mcq-test',
      subject: 'DT',
      testDate: '2026-12-09',
      score: 18,
      total: 20,
      scorePct: 90,
      attempts: 2,
      lastAt: '2026-12-09T09:00:00+05:30',
      answerUrl: '/api/student-tests/answer-sheet/AS-123',
    }],
    pending: [{
      key: 'TST-PENDING',
      testId: 'TST-PENDING',
      title: 'GST Paper',
      kind: 'paper-test',
      subject: 'GST',
      testDate: '2026-12-10',
    }],
    audienceUnknown: [],
  };

  await act(async () => root.render(<StudentTestsSummary tests={tests} />));
  expect(host.querySelector('[data-testid="given-test-TST-GIVEN"]').textContent).toContain('18/20');
  expect(host.querySelector('[data-testid="given-test-TST-GIVEN"]').textContent).toContain('90%');
  expect(host.querySelector('[data-testid="pending-test-TST-PENDING"]').textContent).toContain('Not submitted');

  await act(async () => host.querySelector('[data-testid="test-answer-TST-GIVEN"]').click());
  expect(openTestAnswerSheet).toHaveBeenCalledWith('/api/student-tests/answer-sheet/AS-123');
});

test('solved section shows chapter states, immediately visible answer keys, proof history and load more', async () => {
  const fetchNextPage = jest.fn();
  useStudentSolvedHistory.mockReturnValue(infiniteResult([
    {
      date: '2026-12-09',
      totalSolved: 12,
      items: [{
        subject: 'DT',
        sheetName: 'PGBP Sheet',
        count: 12,
        mentorProofUrl: 'https://drive.google.com/file/d/solvedFile123/view',
      }],
    },
  ], { hasNextPage: true, fetchNextPage }));
  const solved = {
    totalQuestions: 26,
    totalSheets: 3,
    chaptersCompleted: 1,
    chaptersPending: 1,
    streak: 2,
    assignedChapters: [
      {
        chapterId: 'SQCH-DONE',
        subject: 'DT',
        chapterName: 'PGBP',
        targetQuestions: 25,
        questionsSolved: 12,
        dueDate: '2026-12-09',
        submitted: true,
        submittedDate: '2026-12-09',
        mentorProofUrl: 'https://drive.google.com/file/d/solvedFile123/view',
        hasQuestionPaper: true,
        questionPaperUrl: '/api/mentor/api/student-dashboard/solved-chapter-files/SQCH-DONE/question',
        hasAnswerKey: true,
        answerUnlocked: true,
        answerKeyUrl: '/api/mentor/api/student-dashboard/solved-chapter-files/SQCH-DONE/answer',
      },
      {
        chapterId: 'SQCH-PENDING',
        subject: 'GST',
        chapterName: 'Input Tax Credit',
        targetQuestions: 20,
        questionsSolved: 0,
        dueDate: '2026-12-01',
        submitted: false,
        hasAnswerKey: true,
        // Even a stale/legacy false flag must not hide an assigned student's key.
        answerUnlocked: false,
        answerKeyUrl: '/api/mentor/api/student-dashboard/solved-chapter-files/SQCH-PENDING/answer',
        answerKeyText: 'Suggested solution notes are visible before submission.',
      },
    ],
  };

  await act(async () => root.render(<StudentSolvedSummary studentId="UMP9001" solved={solved} />));
  expect(useStudentSolvedHistory).toHaveBeenCalledWith('UMP9001');
  expect(host.textContent).toContain('26');
  expect(host.querySelector('[data-testid="solved-chapter-SQCH-DONE"]').textContent).toContain('Submitted');
  expect(host.querySelector('[data-testid="solved-question-paper-SQCH-DONE"]')).not.toBeNull();
  expect(host.querySelector('[data-testid="solved-answer-key-SQCH-DONE"]')).not.toBeNull();
  expect(host.querySelector('[data-testid="solved-chapter-SQCH-PENDING"]').textContent).toContain('Overdue');
  expect(host.querySelector('[data-testid="solved-answer-key-SQCH-PENDING"]')).not.toBeNull();
  expect(host.querySelector('[data-testid="solved-answer-text-SQCH-PENDING"]').textContent).toContain(
    'Suggested solution notes are visible before submission.',
  );
  expect(host.querySelector('[data-testid="solved-answer-key-locked-SQCH-PENDING"]')).toBeNull();
  expect(host.querySelector('[data-testid="solved-entry-2026-12-09"]').textContent).toContain('PGBP Sheet');
  expect(host.querySelector('[data-testid="solved-entry-2026-12-09"] a').getAttribute('href')).toBe('https://drive.google.com/file/d/solvedFile123/view');

  await act(async () => host.querySelector('[data-testid="solved-load-more"]').click());
  expect(fetchNextPage).toHaveBeenCalledTimes(1);
});
