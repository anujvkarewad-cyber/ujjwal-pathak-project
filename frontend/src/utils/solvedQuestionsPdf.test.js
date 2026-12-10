import jsPDF from 'jspdf';
import autoTable from 'jspdf-autotable';
import { downloadSolvedQuestionsPdf } from './solvedQuestionsPdf';

jest.mock('jspdf', () => jest.fn());
jest.mock('jspdf-autotable', () => jest.fn());

function createDoc(pages = 3) {
  return {
    internal: {
      pageSize: {
        getWidth: () => 297,
        getHeight: () => 210,
      },
      getNumberOfPages: jest.fn(() => pages),
    },
    setProperties: jest.fn(),
    setFillColor: jest.fn(),
    setDrawColor: jest.fn(),
    roundedRect: jest.fn(),
    setTextColor: jest.fn(),
    setFont: jest.fn(),
    setFontSize: jest.fn(),
    text: jest.fn(),
    splitTextToSize: jest.fn((text) => [text]),
    rect: jest.fn(),
    setPage: jest.fn(),
    addPage: jest.fn(),
    link: jest.fn(),
    save: jest.fn(),
  };
}

let doc;

beforeEach(() => {
  doc = createDoc();
  jsPDF.mockImplementation(() => doc);
  autoTable.mockReset();
});

test('PDF report includes summary, subject-wise status, pending/exempt details, and linked sheet appendix', () => {
  const rows = [
    {
      studentId: 'UMP1002',
      studentName: 'Fully Exempt',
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
    {
      studentId: 'UMP1003',
      studentName: 'Submitter',
      batch: 'After Result Batch 1',
      group: 'Group 1',
      status: 'submitted',
      exemptionStatus: 'Not exempt',
      exemptSubjects: [],
      applicableSubjects: ['Accounts', 'Law', 'DT', 'GST'],
      pendingSubjects: ['Accounts', 'Law', 'GST'],
      submittedSubjects: ['DT'],
      totalSolved: 14,
      bySubject: { DT: 14 },
      sheets: [
        {
          date: '2026-12-10',
          subject: 'DT',
          count: 14,
          sheetName: 'Ch 4 — PGBP',
          proofUrl: '/api/proof-file?fileId=dtDriveFile123',
        },
      ],
    },
    {
      studentId: 'UMP1001',
      studentName: 'Partial Exempt',
      batch: 'After Result Batch 1',
      group: 'Group 1',
      status: 'not_submitted',
      exemptionStatus: 'Partially exempt',
      exemptSubjects: ['Law'],
      applicableSubjects: ['Accounts', 'Law', 'DT', 'GST'],
      pendingSubjects: ['Accounts', 'DT', 'GST'],
      submittedSubjects: [],
      totalSolved: 0,
      bySubject: {},
      sheets: [],
    },
  ];

  const filename = downloadSolvedQuestionsPdf(rows, {
    fromDate: '2026-12-10',
    toDate: '2026-12-12',
    batch: 'After Result Batch 1',
    group: 'Group 1',
    subject: 'All Subjects',
    chapterName: 'Ch 4 — PGBP',
    statusFilter: 'all',
    search: 'UMP',
  });

  expect(jsPDF).toHaveBeenCalledWith({ orientation: 'landscape', unit: 'mm', format: 'a4' });
  expect(filename).toBe('solved-questions-report-2026-12-10-to-2026-12-12.pdf');
  expect(doc.save).toHaveBeenCalledWith(filename);
  expect(autoTable).toHaveBeenCalledTimes(2);

  const reportTable = autoTable.mock.calls[0][1];
  expect(reportTable.head[0]).toEqual(expect.arrayContaining([
    'Student',
    'Student ID',
    'Batch / Group',
    'Status / exemption',
    'Pending subjects',
    'Exempt subjects',
    'Qs',
    'Sheets',
  ]));

  const partial = reportTable.body.find((row) => row[2] === 'UMP1001');
  expect(partial[4]).toBe('Not Submitted\nPartially exempt');
  expect(partial.slice(5, 13)).toEqual(['P', 'E', 'P', 'P', '-', '-', '-', '-']);
  expect(partial[13]).toBe('Accounts, DT, GST');
  expect(partial[14]).toBe('Law');

  const fullyExempt = reportTable.body.find((row) => row[2] === 'UMP1002');
  expect(fullyExempt[4]).toBe('Exempt\nFully exempt');
  expect(fullyExempt.slice(5, 13)).toEqual(['E', 'E', 'E', 'E', '-', '-', '-', '-']);
  expect(fullyExempt[13]).toBe('-');
  expect(fullyExempt[14]).toBe('Accounts, Law, DT, GST');

  const submitted = reportTable.body.find((row) => row[2] === 'UMP1003');
  expect(submitted.slice(5, 13)).toEqual(['P', 'P', 'S', 'P', '-', '-', '-', '-']);
  expect(submitted[15]).toBe(14);
  expect(submitted[16]).toBe(1);

  const textCalls = doc.text.mock.calls.map((call) => call[0]);
  expect(textCalls).toEqual(expect.arrayContaining([
    'STUDENTS',
    'SUBMITTED',
    'PENDING',
    'FULLY EXEMPT',
    'QUESTIONS SOLVED',
    'SHEETS UPLOADED',
  ]));
  expect(textCalls.some((text) => String(text).includes('Search: UMP'))).toBe(true);
  expect(textCalls.some((text) => String(text).includes('Page 1 of 3'))).toBe(true);

  const statusCell = { raw: 'Not Submitted\nPartially exempt', styles: {} };
  reportTable.didParseCell({ section: 'body', column: { index: 4 }, cell: statusCell });
  expect(statusCell.styles.fillColor).toEqual([255, 228, 230]);
  expect(statusCell.styles.textColor).toEqual([190, 18, 60]);

  const exemptCell = { raw: 'E', styles: {} };
  reportTable.didParseCell({ section: 'body', column: { index: 6 }, cell: exemptCell });
  expect(exemptCell.styles.fillColor).toEqual([237, 233, 254]);
  expect(exemptCell.styles.textColor).toEqual([109, 40, 217]);

  const sheetTable = autoTable.mock.calls[1][1];
  expect(sheetTable.head[0]).toEqual(['#', 'Student', 'Student ID', 'Date', 'Subject', 'Qs', 'Sheet / Topic', 'Proof']);
  expect(sheetTable.body[0][1]).toBe('Submitter');
  expect(sheetTable.body[0][2]).toBe('UMP1003');
  expect(sheetTable.body[0][4]).toBe('DT');
  expect(sheetTable.body[0][5]).toBe(14);
  expect(sheetTable.body[0][6]).toBe('Ch 4 — PGBP');
  expect(sheetTable.body[0][7]).toBe('Open proof');

  sheetTable.didDrawCell({
    section: 'body',
    column: { index: 7 },
    row: { index: 0 },
    cell: { x: 10, y: 20, width: 24, height: 8 },
  });
  expect(doc.link).toHaveBeenCalledWith(11, 21, 22, 6, {
    url: 'https://drive.google.com/file/d/dtDriveFile123/view',
  });
});

test('PDF derives pending subjects and subject codes when report arrays are absent', () => {
  downloadSolvedQuestionsPdf([
    {
      studentId: 'UMP2002',
      studentName: 'Group Two Student',
      batch: 'Before Result Batch 1',
      group: 'Group 2',
      status: 'not_submitted',
      exemptSubjects: ['Audit'],
      totalSolved: 5,
      bySubject: { FM: 5 },
      sheets: [],
    },
  ], {
    fromDate: '2026-12-10',
    toDate: '2026-12-10',
  });

  const reportTable = autoTable.mock.calls[0][1];
  const row = reportTable.body[0];
  expect(row[4]).toBe('Not Submitted\nPartially exempt');
  expect(row.slice(5, 13)).toEqual(['-', '-', '-', '-', 'P', 'E', 'S', 'P']);
  expect(row[13]).toBe('Costing, SM');
  expect(row[14]).toBe('Audit');
});

test('PDF handles an empty report without drawing a student table', () => {
  doc.internal.getNumberOfPages.mockReturnValue(1);
  downloadSolvedQuestionsPdf([], {
    fromDate: '2026-12-10',
    toDate: '2026-12-12',
  });

  expect(autoTable).not.toHaveBeenCalled();
  expect(doc.text).toHaveBeenCalledWith('No students match the selected filters.', 12, 84);
  expect(doc.save).toHaveBeenCalledWith('solved-questions-report-2026-12-10-to-2026-12-12.pdf');
});
