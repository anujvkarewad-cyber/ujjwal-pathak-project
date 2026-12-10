import React, { act } from 'react';
import { createRoot } from 'react-dom/client';

jest.mock(
  'react-router-dom',
  () => ({
    Link: ({ to, children, ...props }) =>
      require('react').createElement('a', { href: to, ...props }, children),
  }),
  { virtual: true },
);

jest.mock('sonner', () => ({
  toast: { success: jest.fn(), error: jest.fn(), info: jest.fn() },
}));

jest.mock('@/components/students/StudentAccessToggle', () => () =>
  require('react').createElement('span', { 'data-testid': 'mock-access-toggle' }, 'Access ON'),
);

const mockDownloadPdf = jest.fn();
jest.mock('@/utils/solvedQuestionsPdf', () => ({
  downloadSolvedQuestionsPdf: (...args) => mockDownloadPdf(...args),
}));

const mockMutateAsync = jest.fn().mockResolvedValue({ remindedCount: 1 });
const mockCreateChapterAsync = jest.fn().mockResolvedValue({
  ok: true,
  chapter: { chapterId: 'SQCH-NEW-1', subject: 'DT', chapterName: 'Ch 4 — PGBP' },
});

jest.mock('@/api/hooks', () => ({
  useSolvedQuestionsReport: jest.fn(),
  useCreateSolvedQuestionChapter: () => ({
    isPending: false,
    mutateAsync: mockCreateChapterAsync,
  }),
  useDeleteSolvedQuestionChapter: () => ({
    isPending: false,
    mutateAsync: jest.fn().mockResolvedValue({ ok: true }),
  }),
  useRemindSolvedQuestions: () => ({
    isPending: false,
    mutateAsync: mockMutateAsync,
  }),
  useSendFeedback: () => ({
    isPending: false,
    mutateAsync: jest.fn().mockResolvedValue({ ok: true }),
  }),
}));

import { useSolvedQuestionsReport } from '@/api/hooks';
import SolvedQuestions from './SolvedQuestions';

global.IS_REACT_ACT_ENVIRONMENT = true;

test('renders separate DT and GST cards, submitted vs not-submitted rows, Drive proof links, and reminder flow', async () => {
  useSolvedQuestionsReport.mockReturnValue({
    isLoading: false,
    isFetching: false,
    error: null,
    refetch: jest.fn(),
    data: {
      batches: ['All Batches', 'Last 25 days planner batch'],
      testSummary: { total: 2, expected: 2, submitted: 1, pending: 1 },
      tests: [
        { testId: 'MT-1', subject: 'DT', title: 'DT Test 1', group: 'Group 1', expectedCount: 1, submittedCount: 1, notSubmittedCount: 0 },
        { testId: 'MT-2', subject: 'GST', title: 'GST Test 1', group: 'Group 1', expectedCount: 1, submittedCount: 0, notSubmittedCount: 1 },
      ],
      chapters: [
        {
          chapterId: 'SQCH-DT-04',
          subject: 'DT',
          chapterName: 'Ch 4 — PGBP',
          targetQuestions: 25,
          submittedCount: 1,
          notSubmittedCount: 1,
        },
      ],
      summary: {
        expectedCount: 2,
        submittedCount: 1,
        submittedSolvedCount: 1,
        loggedOnlyCount: 0,
        notSubmittedCount: 1,
        excusedCount: 0,
        submissionRate: 50,
        totalQuestionsSolved: 22,
        totalSheetsUploaded: 2,
      },
      subjectTotals: [
        { subject: 'Accounts', group: 'group1', questionsSolved: 0, studentsSubmitted: 0 },
        { subject: 'Law', group: 'group1', questionsSolved: 0, studentsSubmitted: 0 },
        { subject: 'DT', group: 'group1', questionsSolved: 14, studentsSubmitted: 1 },
        { subject: 'GST', group: 'group1', questionsSolved: 8, studentsSubmitted: 1 },
        { subject: 'Costing', group: 'group2', questionsSolved: 0, studentsSubmitted: 0 },
        { subject: 'Audit', group: 'group2', questionsSolved: 0, studentsSubmitted: 0 },
        { subject: 'FM', group: 'group2', questionsSolved: 0, studentsSubmitted: 0 },
        { subject: 'SM', group: 'group2', questionsSolved: 0, studentsSubmitted: 0 },
      ],
      items: [
        {
          studentId: 'UMP1003',
          studentName: 'Charu Defaulter',
          batch: 'Last 25 days planner batch',
          group: 'Both Groups',
          accessEnabled: true,
          notExpected: false,
          status: 'not_submitted',
          hours: 0,
          totalSolved: 0,
          bySubject: { Accounts: 0, Law: 0, DT: 0, GST: 0, Costing: 0, Audit: 0, FM: 0, SM: 0 },
          sheets: [],
        },
        {
          studentId: 'UMP1001',
          studentName: 'Aarav Submitter',
          batch: 'Last 25 days planner batch',
          group: 'Group 1',
          accessEnabled: true,
          notExpected: false,
          status: 'submitted',
          hours: 5.5,
          totalSolved: 22,
          bySubject: { Accounts: 0, Law: 0, DT: 14, GST: 8, Costing: 0, Audit: 0, FM: 0, SM: 0 },
          testRecords: [
            { testId: 'MT-1', subject: 'DT', title: 'DT Test 1', submitted: true },
            { testId: 'MT-2', subject: 'GST', title: 'GST Test 1', submitted: false },
          ],
          sheets: [
            {
              date: '2026-11-28',
              subject: 'DT',
              sheetName: 'PGBP Sheet 2',
              proofUrl: '/api/proof-file?fileId=dtDriveFile123',
            },
          ],
        },
      ],
    },
  });

  const host = document.createElement('div');
  document.body.appendChild(host);
  const root = createRoot(host);
  try {
    await act(async () => {
      root.render(<SolvedQuestions />);
    });

    expect(host.querySelector('[data-testid="sq-test-summary-tests"]').textContent).toContain('2');
    expect(host.querySelector('[data-testid="sq-test-summary-expected"]').textContent).toContain('2');
    expect(host.querySelector('[data-testid="sq-test-summary-submitted"]').textContent).toContain('1');
    expect(host.querySelector('[data-testid="sq-test-summary-pending"]').textContent).toContain('1');
    expect(host.querySelector('[data-testid="sq-subject-card-DT"]')).not.toBeNull();
    expect(host.querySelector('[data-testid="sq-subject-card-GST"]')).not.toBeNull();
    expect(host.querySelector('[data-testid="sq-chapter-pill-SQCH-DT-04"]').textContent).toContain('Ch 4 — PGBP');
    expect(host.querySelector('[data-testid="sq-chapter-pill-SQCH-DT-04"]').textContent).toContain('1 Done');
    expect(host.querySelector('[data-testid="sq-chapter-pill-SQCH-DT-04"]').textContent).toContain('1 Pending');
    expect(host.querySelector('[data-testid="sq-row-UMP1001"]').textContent).toContain('DT:');
    expect(host.querySelector('[data-testid="sq-row-UMP1001"]').textContent).toContain('14');
    expect(host.querySelector('[data-testid="sq-row-UMP1001"]').textContent).toContain('GST:');
    expect(host.querySelector('[data-testid="sq-row-UMP1001"]').textContent).toContain('8');
    expect(host.querySelector('[data-testid="sq-row-tests-UMP1001"]').textContent).toContain('Tests: 1/2 solved | 1 pending');
    expect(host.querySelector('[data-testid="sq-row-tests-UMP1001"]').textContent).toContain('GST Test 1');
    expect(host.querySelector('[data-testid="sq-row-UMP1003"]').textContent).toContain('Not Submitted');

    const sheetLink = host.querySelector('[data-testid="sq-row-UMP1001"] a[target="_blank"]');
    expect(sheetLink.getAttribute('href')).toBe('https://drive.google.com/file/d/dtDriveFile123/view');

    // Filter to Not Submitted only
    await act(async () => {
      host.querySelector('[data-testid="sq-kpi-not-submitted"]').click();
    });
    expect(host.querySelector('[data-testid="sq-row-UMP1003"]')).not.toBeNull();
    expect(host.querySelector('[data-testid="sq-row-UMP1001"]')).toBeNull();

    // Open bulk reminder modal and send
    await act(async () => {
      host.querySelector('[data-testid="sq-remind-defaulters"]').click();
    });
    const sendBtn = [...host.querySelectorAll('button')].find((b) =>
      b.textContent.includes('Send Reminder (1)'),
    );
    expect(sendBtn).not.toBeUndefined();
    await act(async () => {
      sendBtn.click();
    });
    expect(mockMutateAsync).toHaveBeenCalledWith(
      expect.objectContaining({ studentIds: ['UMP1003'] }),
    );
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});

test('scoped BatchWorkspace Create Chapter locks target batch & group, marks exclusiveGroup=true, and hides other cohorts', async () => {
  mockCreateChapterAsync.mockClear();
  useSolvedQuestionsReport.mockReturnValue({
    isLoading: false,
    isFetching: false,
    error: null,
    refetch: jest.fn(),
    data: {
      batches: ['All Batches', 'Before Result Batch 1', 'After Result Batch 1'],
      chapters: [
        {
          chapterId: 'SQCH-BRB1-G1',
          subject: 'DT',
          chapterName: 'Ch 4 — PGBP (BRB1 G1)',
          batch: 'Before Result Batch 1',
          group: 'Group 1',
          submittedCount: 2,
          notSubmittedCount: 1,
        },
        {
          chapterId: 'SQCH-ARB1-G1',
          subject: 'DT',
          chapterName: 'Ch 4 — PGBP (ARB1 Leak)',
          batch: 'After Result Batch 1',
          group: 'Group 1',
          submittedCount: 0,
          notSubmittedCount: 5,
        },
        {
          chapterId: 'SQCH-BRB1-BOTH',
          subject: 'DT',
          chapterName: 'Ch 4 — PGBP (BRB1 Both Leak)',
          batch: 'Before Result Batch 1',
          group: 'Both Groups',
          submittedCount: 0,
          notSubmittedCount: 3,
        },
      ],
      summary: {
        expectedCount: 3,
        submittedCount: 2,
        submittedSolvedCount: 2,
        loggedOnlyCount: 0,
        notSubmittedCount: 1,
        excusedCount: 0,
        submissionRate: 67,
        totalQuestionsSolved: 50,
        totalSheetsUploaded: 2,
      },
      subjectTotals: [],
      items: [],
    },
  });

  const host = document.createElement('div');
  document.body.appendChild(host);
  const root = createRoot(host);
  try {
    await act(async () => {
      root.render(
        <SolvedQuestions
          scopedBatch="Before Result Batch 1"
          scopedGroup="Group 1"
        />,
      );
    });

    // Only the matching batch+group chapter pill is shown
    expect(host.querySelector('[data-testid="sq-chapter-pill-SQCH-BRB1-G1"]')).not.toBeNull();
    expect(host.querySelector('[data-testid="sq-chapter-pill-SQCH-ARB1-G1"]')).toBeNull();
    expect(host.querySelector('[data-testid="sq-chapter-pill-SQCH-BRB1-BOTH"]')).toBeNull();

    // Open Create Chapter form
    await act(async () => {
      host.querySelector('[data-testid="sq-open-create-chapter"]').click();
    });

    expect(host.querySelector('[data-testid="sq-chapter-locked-cohort"]').textContent).toContain(
      'Before Result Batch 1 · Group 1',
    );
    const subjOptions = [
      ...host.querySelectorAll('[data-testid="sq-chapter-subject-input"] option'),
    ].map((o) => o.value);
    expect(subjOptions).toEqual(['Accounts', 'Law', 'DT', 'GST']);

    const input = host.querySelector('[data-testid="sq-chapter-name-input"]');
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(
        input,
        'Ch 5 — Capital Gains',
      );
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await act(async () => {
      host
        .querySelector('[data-testid="sq-create-chapter-form"]')
        .dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });

    expect(mockCreateChapterAsync).toHaveBeenCalledWith(
      expect.objectContaining({
        subject: 'DT',
        chapterName: 'Ch 5 — Capital Gains',
        batch: 'Before Result Batch 1',
        batches: ['Before Result Batch 1'],
        group: 'Group 1',
        groups: ['Group 1'],
        exclusiveGroup: true,
      }),
    );
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});

test('multi-select checkboxes publish one chapter across multiple batches & groups with Question Paper and locked Answer Key', async () => {
  mockCreateChapterAsync.mockClear();
  useSolvedQuestionsReport.mockReturnValue({
    isLoading: false,
    isFetching: false,
    error: null,
    refetch: jest.fn(),
    data: {
      batches: ['All Batches', 'Before Result Batch 1', 'After Result Batch'],
      chapters: [
        {
          chapterId: 'SQCH-MULTI-01',
          subject: 'GST',
          chapterName: 'Ch 2 — Supply under GST',
          batch: '2 Batches',
          batches: ['Before Result Batch 1', 'After Result Batch'],
          group: 'Group 1 + Group 2',
          groups: ['Group 1', 'Group 2'],
          hasQuestionPaper: true,
          hasAnswerKey: true,
          answerKeyFileId: 'ak-file-01',
          targetQuestions: 30,
          submittedCount: 4,
          notSubmittedCount: 2,
        },
      ],
      summary: {
        expectedCount: 6,
        submittedCount: 4,
        submittedSolvedCount: 4,
        loggedOnlyCount: 0,
        notSubmittedCount: 2,
        excusedCount: 0,
        submissionRate: 67,
        totalQuestionsSolved: 120,
        totalSheetsUploaded: 4,
      },
      subjectTotals: [],
      items: [],
    },
  });

  const host = document.createElement('div');
  document.body.appendChild(host);
  const root = createRoot(host);
  try {
    await act(async () => {
      root.render(
        <SolvedQuestions
          scopedBatch="Before Result Batch 1"
          scopedGroup="Group 1"
        />,
      );
    });

    // Multi-cohort chapter is visible inside Before Result Batch 1 · Group 1 and displays QP + Key badges
    const pill = host.querySelector('[data-testid="sq-chapter-pill-SQCH-MULTI-01"]');
    expect(pill).not.toBeNull();
    expect(pill.textContent).toContain('QP');
    expect(pill.textContent).toContain('Key');

    // Open Create Chapter form and also tick After Result Batch + Group 2
    await act(async () => {
      host.querySelector('[data-testid="sq-open-create-chapter"]').click();
    });

    await act(async () => {
      host.querySelector('[data-testid="sq-batch-checkbox-After Result Batch"] input').click();
      host.querySelector('[data-testid="sq-group-checkbox-Group 2"] input').click();
    });

    expect(host.querySelector('[data-testid="sq-chapter-locked-cohort"]').textContent).toContain(
      '2 Batches (Before Result Batch 1, After Result Batch) · Group 1 + Group 2',
    );

    const nameInput = host.querySelector('[data-testid="sq-chapter-name-input"]');
    const akTextInput = host.querySelector('[data-testid="sq-chapter-ak-text-input"]');
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(
        nameInput,
        'Ch 7 — ITC Practice Sheet',
      );
      nameInput.dispatchEvent(new Event('input', { bubbles: true }));
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(
        akTextInput,
        'Refer to ICAI RTP May 26 Q4 working note',
      );
      akTextInput.dispatchEvent(new Event('input', { bubbles: true }));
    });

    const qpFile = new File(['%PDF-1.4 question paper'], 'itc-questions.pdf', {
      type: 'application/pdf',
    });
    const akFile = new File(['%PDF-1.4 answer key'], 'itc-solutions.pdf', {
      type: 'application/pdf',
    });
    const qpInput = host.querySelector('[data-testid="sq-chapter-qp-input"]');
    const akInput = host.querySelector('[data-testid="sq-chapter-ak-input"]');
    await act(async () => {
      Object.defineProperty(qpInput, 'files', { value: [qpFile], configurable: true });
      qpInput.dispatchEvent(new Event('change', { bubbles: true }));
      Object.defineProperty(akInput, 'files', { value: [akFile], configurable: true });
      akInput.dispatchEvent(new Event('change', { bubbles: true }));
    });

    await act(async () => {
      host
        .querySelector('[data-testid="sq-create-chapter-form"]')
        .dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      await new Promise((r) => setTimeout(r, 40));
    });

    expect(mockCreateChapterAsync).toHaveBeenCalledWith(
      expect.objectContaining({
        chapterName: 'Ch 7 — ITC Practice Sheet',
        batch: '2 Batches',
        batches: ['Before Result Batch 1', 'After Result Batch'],
        group: 'Group 1 + Group 2',
        groups: ['Group 1', 'Group 2'],
        exclusiveGroup: true,
        answerKeyText: 'Refer to ICAI RTP May 26 Q4 working note',
        requireProofForAnswer: true,
        questionPaperFile: expect.objectContaining({
          fileName: 'itc-questions.pdf',
          mimeType: 'application/pdf',
        }),
        answerKeyFile: expect.objectContaining({
          fileName: 'itc-solutions.pdf',
          mimeType: 'application/pdf',
        }),
      }),
    );
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});

test('shows exempt students and their exempt subjects in the solved report', async () => {
  useSolvedQuestionsReport.mockReturnValue({
    isLoading: false,
    isFetching: false,
    error: null,
    refetch: jest.fn(),
    data: {
      batches: ['All Batches', 'After Result Batch 1'],
      chapters: [
        {
          chapterId: 'SQCH-G1-DT',
          subject: 'DT',
          chapterName: 'Ch 4 — PGBP',
          group: 'Group 1',
          targetQuestions: 25,
          expectedCount: 1,
          submittedCount: 0,
          notSubmittedCount: 1,
        },
      ],
      tests: [
        {
          testId: 'MT-G1-DT',
          subject: 'DT',
          title: 'DT Test 1',
          chapterName: 'DT Test 1',
          group: 'Group 1',
          expectedCount: 1,
          submittedCount: 0,
          notSubmittedCount: 1,
        },
      ],
      summary: {
        expectedCount: 1,
        submittedCount: 0,
        submittedSolvedCount: 0,
        loggedOnlyCount: 0,
        notSubmittedCount: 0,
        excusedCount: 1,
        exemptCount: 1,
        submissionRate: 0,
        totalQuestionsSolved: 0,
        totalSheetsUploaded: 0,
      },
      subjectTotals: [],
      items: [
        {
          studentId: 'UMP2001',
          studentName: 'Exempt Student',
          batch: 'After Result Batch 1',
          group: 'Group 1',
          status: 'exempt',
          exemptionStatus: 'Fully exempt',
          exemptSubjects: ['Accounts', 'Law', 'DT', 'GST'],
          applicableSubjects: ['Accounts', 'Law', 'DT', 'GST'],
          pendingSubjects: [],
          submittedSubjects: [],
          totalSolved: 0,
          bySubject: {},
          sheets: [],
        },
      ],
    },
  });

  const host = document.createElement('div');
  document.body.appendChild(host);
  const root = createRoot(host);
  try {
    await act(async () => root.render(<SolvedQuestions />));
    const row = host.querySelector('[data-testid="sq-row-UMP2001"]');
    expect(row.textContent).toContain('Exempt');
    expect(row.textContent).toContain('Accounts, Law, DT, GST');
    expect(host.querySelector('[data-testid="sq-export-csv"]')).toBeNull();
    const exportPdfButton = host.querySelector('[data-testid="sq-export-pdf"]');
    expect(exportPdfButton).not.toBeNull();
    expect(exportPdfButton.textContent).toContain('Export PDF');
    await act(async () => exportPdfButton.click());
    expect(mockDownloadPdf).toHaveBeenCalledWith(
      [expect.objectContaining({ studentId: 'UMP2001', status: 'exempt' })],
      expect.objectContaining({
        batch: 'All Batches',
        group: 'All Groups',
        subject: 'All Subjects',
        statusFilter: 'all',
        search: '',
        chapters: [expect.objectContaining({ chapterId: 'SQCH-G1-DT' })],
        tests: [expect.objectContaining({ testId: 'MT-G1-DT' })],
      }),
    );
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});


