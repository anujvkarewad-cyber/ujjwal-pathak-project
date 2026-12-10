const mockCreatedDocs = [];

jest.mock('jspdf', () => {
  global.TextEncoder = require('util').TextEncoder;
  global.TextDecoder = require('util').TextDecoder;
  const actual = jest.requireActual('jspdf');
  class TestJsPDF extends actual.default {
    constructor(...args) {
      super(...args);
      this.save = jest.fn();
      mockCreatedDocs.push(this);
    }
  }
  return { __esModule: true, default: TestJsPDF };
});

import { downloadSolvedQuestionsPdf } from './solvedQuestionsPdf';

test('real jsPDF/autoTable generates a paginated PDF with student, chapter, submission-detail, and sheet tables', () => {
  mockCreatedDocs.length = 0;
  const rows = Array.from({ length: 45 }, (_, index) => {
    const isGroupOne = index % 2 === 0;
    const isPending = index % 3 === 0;
    const submittedSubject = isGroupOne ? 'DT' : 'FM';
    return {
      studentId: `UMP${String(3000 + index)}`,
      studentName: `Student ${index + 1}`,
      batch: 'After Result Batch 1',
      group: isGroupOne ? 'Group 1' : 'Group 2',
      status: isPending ? 'not_submitted' : 'submitted',
      exemptionStatus: 'Not exempt',
      exemptSubjects: [],
      applicableSubjects: isGroupOne ? ['Accounts', 'Law', 'DT', 'GST'] : ['Costing', 'Audit', 'FM', 'SM'],
      pendingSubjects: isPending
        ? (isGroupOne ? ['Accounts', 'Law', 'DT', 'GST'] : ['Costing', 'Audit', 'FM', 'SM'])
        : [],
      submittedSubjects: isPending ? [] : [submittedSubject],
      totalSolved: isPending ? 0 : 12,
      bySubject: isPending ? {} : { [submittedSubject]: 12 },
      sheets: isPending ? [] : [{
        date: '2026-12-10',
        subject: submittedSubject,
        chapterId: `SQCH-${index + 1}`,
        count: 12,
        sheetName: `Practice Sheet ${index + 1}`,
        proofUrl: '/api/proof-file?fileId=proofFile123',
      }],
      chapterRecords: [{
        chapterId: `SQCH-${index + 1}`,
        subject: submittedSubject,
        chapterName: `Chapter ${index + 1}`,
        status: isPending ? 'pending' : 'submitted',
        submitted: !isPending,
        questionsSolved: isPending ? 0 : 12,
        submittedDate: isPending ? '' : '2026-12-10',
      }],
    };
  });

  const filename = downloadSolvedQuestionsPdf(rows, {
    fromDate: '2026-12-10',
    toDate: '2026-12-12',
    batch: 'After Result Batch 1',
    group: 'All Groups',
    subject: 'All Subjects',
    chapters: [
      {
        chapterId: 'SQCH-INT-DT',
        subject: 'DT',
        chapterName: 'Integration DT Chapter',
        group: 'Group 1',
        targetQuestions: 20,
        expectedCount: 45,
        submittedCount: 30,
        notSubmittedCount: 15,
        submissionRate: 67,
      },
      {
        chapterId: 'SQCH-INT-FM',
        subject: 'FM',
        chapterName: 'Integration FM Chapter',
        group: 'Group 2',
        targetQuestions: 20,
        expectedCount: 45,
        submittedCount: 30,
        notSubmittedCount: 15,
        submissionRate: 67,
      },
    ],
  });

  expect(filename).toBe('solved-questions-report-2026-12-10-to-2026-12-12.pdf');
  expect(mockCreatedDocs).toHaveLength(1);
  const doc = mockCreatedDocs[0];
  expect(doc.save).toHaveBeenCalledWith(filename);
  expect(doc.internal.getNumberOfPages()).toBeGreaterThan(2);

  const bytes = new Uint8Array(doc.output('arraybuffer'));
  expect(String.fromCharCode(...bytes.slice(0, 4))).toBe('%PDF');
  expect(bytes.byteLength).toBeGreaterThan(5000);
});
