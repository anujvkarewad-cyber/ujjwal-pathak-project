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

test('PDF report lists submitted subjects, exact submitted work, pending work, exemptions, and linked proofs', () => {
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
  expect(autoTable).toHaveBeenCalledTimes(3);

  const reportTable = autoTable.mock.calls[0][1];
  expect(reportTable.head[0]).toEqual(expect.arrayContaining([
    'Student',
    'Student ID',
    'Batch / Group',
    'Status / exemption',
    'Submitted subjects',
    'Pending subjects',
    'Exempt subjects',
    'Qs',
    'Sheets',
  ]));

  const partial = reportTable.body.find((row) => row[2] === 'UMP1001');
  expect(partial[4]).toBe('Not Submitted\nPartially exempt');
  expect(partial.slice(5, 13)).toEqual(['P', 'E', 'P', 'P', '-', '-', '-', '-']);
  expect(partial[13]).toBe('-');
  expect(partial[14]).toBe('Accounts, DT, GST');
  expect(partial[15]).toBe('Law');
  expect(partial[16]).toBe(0);
  expect(partial[17]).toBe(0);

  const fullyExempt = reportTable.body.find((row) => row[2] === 'UMP1002');
  expect(fullyExempt[4]).toBe('Exempt\nFully exempt');
  expect(fullyExempt.slice(5, 13)).toEqual(['E', 'E', 'E', 'E', '-', '-', '-', '-']);
  expect(fullyExempt[13]).toBe('-');
  expect(fullyExempt[14]).toBe('-');
  expect(fullyExempt[15]).toBe('Accounts, Law, DT, GST');

  const submitted = reportTable.body.find((row) => row[2] === 'UMP1003');
  expect(submitted.slice(5, 13)).toEqual(['P', 'P', 'S', 'P', '-', '-', '-', '-']);
  expect(submitted[13]).toBe('DT');
  expect(submitted[14]).toBe('Accounts, Law, GST');
  expect(submitted[15]).toBe('-');
  expect(submitted[16]).toBe(14);
  expect(submitted[17]).toBe(1);

  const detailTable = autoTable.mock.calls[1][1];
  expect(detailTable.head[0]).toEqual([
    '#',
    'Student / ID',
    'Status / exemption',
    'Submitted work (subject - sheet/chapter - Qs)',
    'Pending / not submitted',
    'Exempt subjects',
  ]);
  const submittedDetail = detailTable.body.find((row) => String(row[1]).includes('UMP1003'));
  expect(submittedDetail[2]).toBe('Submitted\nNot exempt');
  expect(submittedDetail[3]).toBe('DT — Ch 4 — PGBP (14 Qs, 10 Dec 2026)');
  expect(submittedDetail[4]).toBe('Accounts, Law, GST');
  expect(submittedDetail[5]).toBe('-');

  const partialDetail = detailTable.body.find((row) => String(row[1]).includes('UMP1001'));
  expect(partialDetail[3]).toBe('No submission in selected period');
  expect(partialDetail[4]).toBe('Accounts, DT, GST');
  expect(partialDetail[5]).toBe('Law');

  const textCalls = doc.text.mock.calls.map((call) => call[0]);
  expect(textCalls).toEqual(expect.arrayContaining([
    'STUDENTS',
    'SUBMITTED',
    'PENDING',
    'FULLY EXEMPT',
    'QUESTIONS SOLVED',
    'SHEETS UPLOADED',
    'Student-wise Submission Details',
    'Submission Sheet Details',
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

  const sheetTable = autoTable.mock.calls[2][1];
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

test('PDF derives submitted and pending subjects from sheet data when report arrays are absent', () => {
  downloadSolvedQuestionsPdf([
    {
      studentId: 'UMP2002',
      studentName: 'Group Two Student',
      batch: 'Before Result Batch 1',
      group: 'Group 2',
      status: 'submitted',
      exemptSubjects: ['Audit'],
      totalSolved: 5,
      bySubject: { FM: 5 },
      sheets: [
        {
          date: '2026-12-10',
          subject: 'FM',
          count: 5,
          sheetName: 'FM Practice Sheet',
          proofUrl: '/api/proof-file?fileId=fmProof123',
        },
      ],
    },
  ], {
    fromDate: '2026-12-10',
    toDate: '2026-12-10',
  });

  const reportTable = autoTable.mock.calls[0][1];
  const row = reportTable.body[0];
  expect(row[4]).toBe('Submitted\nPartially exempt');
  expect(row.slice(5, 13)).toEqual(['-', '-', '-', '-', 'P', 'E', 'S', 'P']);
  expect(row[13]).toBe('FM');
  expect(row[14]).toBe('Costing, SM');
  expect(row[15]).toBe('Audit');

  const detailTable = autoTable.mock.calls[1][1];
  expect(detailTable.body[0][3]).toBe('FM — FM Practice Sheet (5 Qs, 10 Dec 2026)');
  expect(detailTable.body[0][4]).toBe('Costing, SM');
  expect(detailTable.body[0][5]).toBe('Audit');
});

test('PDF groups multiple submitted sheets by subject while keeping exact chapter names and totals', () => {
  downloadSolvedQuestionsPdf([
    {
      studentId: 'UMP3001',
      studentName: 'Multi Sheet Student',
      batch: 'After Result Batch 1',
      group: 'Group 1',
      status: 'submitted',
      applicableSubjects: ['Accounts', 'Law', 'DT', 'GST'],
      exemptSubjects: [],
      totalSolved: 32,
      bySubject: { DT: 24, GST: 8 },
      sheets: [
        { date: '2026-12-10', subject: 'DT', count: 14, sheetName: 'Ch 4 — PGBP' },
        { date: '2026-12-10', subject: 'DT', count: 10, sheetName: 'Ch 5 — Capital Gains' },
        { date: '2026-12-11', subject: 'GST', count: 8, sheetName: 'ITC Practice' },
      ],
    },
  ], {
    fromDate: '2026-12-10',
    toDate: '2026-12-12',
  });

  const reportTable = autoTable.mock.calls[0][1];
  expect(reportTable.body[0][13]).toBe('DT, GST');
  expect(reportTable.body[0][14]).toBe('Accounts, Law');

  const detailTable = autoTable.mock.calls[1][1];
  expect(detailTable.body[0][3]).toBe([
    'DT — Ch 4 — PGBP; Ch 5 — Capital Gains (24 Qs, 10 Dec 2026)',
    'GST — ITC Practice (8 Qs, 11 Dec 2026)',
  ].join('\n'));
  expect(detailTable.body[0][4]).toBe('Accounts, Law');
});

test('PDF handles an empty report without drawing student tables', () => {
  doc.internal.getNumberOfPages.mockReturnValue(1);
  downloadSolvedQuestionsPdf([], {
    fromDate: '2026-12-10',
    toDate: '2026-12-12',
  });

  expect(autoTable).not.toHaveBeenCalled();
  expect(doc.text).toHaveBeenCalledWith('No students match the selected filters.', 12, 84);
  expect(doc.save).toHaveBeenCalledWith('solved-questions-report-2026-12-10-to-2026-12-12.pdf');
});
