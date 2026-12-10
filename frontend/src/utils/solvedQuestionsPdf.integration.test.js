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

test('real jsPDF/autoTable generates a paginated PDF with student and sheet tables', () => {
  mockCreatedDocs.length = 0;
  const rows = Array.from({ length: 45 }, (_, index) => ({
    studentId: `UMP${String(3000 + index)}`,
    studentName: `Student ${index + 1}`,
    batch: 'After Result Batch 1',
    group: index % 2 === 0 ? 'Group 1' : 'Group 2',
    status: index % 3 === 0 ? 'not_submitted' : 'submitted',
    exemptionStatus: index % 3 === 0 ? 'Not exempt' : 'Not exempt',
    exemptSubjects: [],
    applicableSubjects: index % 2 === 0 ? ['Accounts', 'Law', 'DT', 'GST'] : ['Costing', 'Audit', 'FM', 'SM'],
    pendingSubjects: index % 3 === 0
      ? (index % 2 === 0 ? ['Accounts', 'Law', 'DT', 'GST'] : ['Costing', 'Audit', 'FM', 'SM'])
      : [],
    submittedSubjects: index % 3 === 0 ? [] : ['DT'],
    totalSolved: index % 3 === 0 ? 0 : 12,
    bySubject: index % 3 === 0 ? {} : { DT: 12 },
    sheets: index % 3 === 0 ? [] : [{
      date: '2026-12-10',
      subject: 'DT',
      count: 12,
      sheetName: `Practice Sheet ${index + 1}`,
      proofUrl: '/api/proof-file?fileId=proofFile123',
    }],
  }));

  const filename = downloadSolvedQuestionsPdf(rows, {
    fromDate: '2026-12-10',
    toDate: '2026-12-12',
    batch: 'After Result Batch 1',
    group: 'All Groups',
    subject: 'All Subjects',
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
