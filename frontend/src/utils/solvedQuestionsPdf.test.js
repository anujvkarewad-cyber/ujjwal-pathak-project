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

test('Group 1 PDF shows only Group 1 subjects and systematic submitted/pending details', () => {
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
    statusFilter: 'all',
    search: 'UMP',
  });

  expect(filename).toBe('solved-questions-report-2026-12-10-to-2026-12-12.pdf');
  expect(doc.save).toHaveBeenCalledWith(filename);
  expect(autoTable).toHaveBeenCalledTimes(3);

  const reportTable = autoTable.mock.calls[0][1];
  expect(reportTable.head[0]).toEqual(expect.arrayContaining([
    'Student',
    'Student ID',
    'Batch / Group',
    'Status / exemption',
    'Acc',
    'Law',
    'DT',
    'GST',
    'Submitted subjects',
    'Pending subjects',
    'Exempt subjects',
    'Qs',
    'Sheets',
  ]));
  expect(reportTable.head[0]).not.toEqual(expect.arrayContaining(['Cost', 'Audit', 'FM', 'SM']));

  const partial = reportTable.body.find((row) => row[2] === 'UMP1001');
  expect(partial[4]).toBe('Not Submitted\nPartially exempt');
  expect(partial.slice(5, 9)).toEqual(['P', 'E', 'P', 'P']);
  expect(partial[9]).toBe('-');
  expect(partial[10]).toBe('Accounts, DT, GST');
  expect(partial[11]).toBe('Law');
  expect(partial[12]).toBe(0);
  expect(partial[13]).toBe(0);

  const fullyExempt = reportTable.body.find((row) => row[2] === 'UMP1002');
  expect(fullyExempt[4]).toBe('Exempt\nFully exempt');
  expect(fullyExempt.slice(5, 9)).toEqual(['E', 'E', 'E', 'E']);
  expect(fullyExempt[9]).toBe('-');
  expect(fullyExempt[10]).toBe('-');
  expect(fullyExempt[11]).toBe('Accounts, Law, DT, GST');

  const submitted = reportTable.body.find((row) => row[2] === 'UMP1003');
  expect(submitted.slice(5, 9)).toEqual(['P', 'P', 'S', 'P']);
  expect(submitted[9]).toBe('DT');
  expect(submitted[10]).toBe('Accounts, Law, GST');
  expect(submitted[11]).toBe('-');
  expect(submitted[12]).toBe(14);
  expect(submitted[13]).toBe(1);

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
  expect(submittedDetail[3]).toBe([
    'TOTAL: 1 subject | 14 Qs | 1 sheet',
    'DT | 14 Qs | 1 sheet',
    '  - Ch 4 — PGBP: 14 Qs (10 Dec 2026)',
  ].join('\n'));
  expect(submittedDetail[4]).toBe(['PENDING: 3 subjects', '  - Accounts', '  - Law', '  - GST'].join('\n'));
  expect(submittedDetail[5]).toBe('None');

  const partialDetail = detailTable.body.find((row) => String(row[1]).includes('UMP1001'));
  expect(partialDetail[3]).toBe('No submission in selected period');
  expect(partialDetail[4]).toBe(['PENDING: 3 subjects', '  - Accounts', '  - DT', '  - GST'].join('\n'));
  expect(partialDetail[5]).toBe(['EXEMPT: 1 subject', '  - Law'].join('\n'));

  const textCalls = doc.text.mock.calls.map((call) => call[0]);
  expect(textCalls).toEqual(expect.arrayContaining([
    'STUDENTS',
    'CHAPTERS / TESTS',
    'CHAP. SUBMITTED',
    'CHAP. PENDING',
    'STUDENTS SUBMITTED',
    'STUDENTS PENDING',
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

test('Group 2 PDF derives submitted and pending subjects from sheet data when arrays are absent', () => {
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
    group: 'Group 2',
  });

  const reportTable = autoTable.mock.calls[0][1];
  expect(reportTable.head[0].slice(5, 9)).toEqual(['Cost', 'Audit', 'FM', 'SM']);
  expect(reportTable.head[0]).not.toEqual(expect.arrayContaining(['Acc', 'Law', 'DT', 'GST']));
  const row = reportTable.body[0];
  expect(row[4]).toBe('Submitted\nPartially exempt');
  expect(row.slice(5, 9)).toEqual(['P', 'E', 'S', 'P']);
  expect(row[9]).toBe('FM');
  expect(row[10]).toBe('Costing, SM');
  expect(row[11]).toBe('Audit');

  const detailTable = autoTable.mock.calls[1][1];
  expect(detailTable.body[0][3]).toBe([
    'TOTAL: 1 subject | 5 Qs | 1 sheet',
    'FM | 5 Qs | 1 sheet',
    '  - FM Practice Sheet: 5 Qs (10 Dec 2026)',
  ].join('\n'));
  expect(detailTable.body[0][4]).toBe(['PENDING: 2 subjects', '  - Costing', '  - SM'].join('\n'));
  expect(detailTable.body[0][5]).toBe(['EXEMPT: 1 subject', '  - Audit'].join('\n'));
});

test('PDF groups multiple submitted sheets by subject with a clear total and one line per sheet', () => {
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
    group: 'Group 1',
  });

  const reportTable = autoTable.mock.calls[0][1];
  expect(reportTable.body[0][9]).toBe('DT, GST');
  expect(reportTable.body[0][10]).toBe('Accounts, Law');

  const detailTable = autoTable.mock.calls[1][1];
  expect(detailTable.body[0][3]).toBe([
    'TOTAL: 2 subjects | 32 Qs | 3 sheets',
    'DT | 24 Qs | 2 sheets',
    '  - Ch 4 — PGBP: 14 Qs (10 Dec 2026)',
    '  - Ch 5 — Capital Gains: 10 Qs (10 Dec 2026)',
    'GST | 8 Qs | 1 sheet',
    '  - ITC Practice: 8 Qs (11 Dec 2026)',
  ].join('\n'));
  expect(detailTable.body[0][4]).toBe(['PENDING: 2 subjects', '  - Accounts', '  - Law'].join('\n'));
});

test('Chapter summary shows total, submitted and pending records and respects Group 1 scope', () => {
  downloadSolvedQuestionsPdf([
    {
      studentId: 'UMP4001',
      studentName: 'Chapter Student',
      batch: 'After Result Batch 1',
      group: 'Group 1',
      status: 'submitted',
      applicableSubjects: ['Accounts', 'Law', 'DT', 'GST'],
      submittedSubjects: ['DT'],
      pendingSubjects: ['Accounts', 'Law', 'GST'],
      exemptSubjects: [],
      totalSolved: 12,
      bySubject: { DT: 12 },
      sheets: [{ date: '2026-12-10', subject: 'DT', count: 12, sheetName: 'Ch 4 — PGBP' }],
    },
  ], {
    fromDate: '2026-12-10',
    toDate: '2026-12-12',
    group: 'Group 1',
    chapters: [
      {
        chapterId: 'SQCH-DT-1',
        subject: 'DT',
        chapterName: 'Ch 4 — PGBP',
        group: 'Group 1',
        targetQuestions: 25,
        expectedCount: 3,
        submittedCount: 2,
        notSubmittedCount: 1,
        submissionRate: 67,
      },
      {
        chapterId: 'SQCH-GST-1',
        subject: 'GST',
        chapterName: 'Ch 1 — ITC',
        group: 'Group 1',
        targetQuestions: 20,
        expectedCount: 3,
        submittedCount: 1,
        notSubmittedCount: 2,
        submissionRate: 33,
      },
      {
        chapterId: 'SQCH-FM-1',
        subject: 'FM',
        chapterName: 'Group 2 only',
        group: 'Group 2',
        targetQuestions: 20,
        expectedCount: 3,
        submittedCount: 0,
        notSubmittedCount: 3,
        submissionRate: 0,
      },
    ],
  });

  expect(autoTable).toHaveBeenCalledTimes(4);
  const chapterTable = autoTable.mock.calls[1][1];
  expect(chapterTable.head[0]).toEqual([
    '#',
    'Subject',
    'Chapter / Test',
    'Target Qs',
    'Expected students',
    'Submitted',
    'Pending',
    'Rate',
  ]);
  expect(chapterTable.body).toHaveLength(2);
  expect(chapterTable.body.map((row) => row[1])).toEqual(['DT', 'GST']);
  expect(chapterTable.body[0]).toEqual([1, 'DT', 'Ch 4 — PGBP', 25, 3, 2, 1, '67%']);

  const textCalls = doc.text.mock.calls.map((call) => call[0]);
  expect(textCalls).toContain('Chapter / Test Summary');
  expect(textCalls.some((text) => String(text).includes('Submitted records: 3/6'))).toBe(true);
  expect(textCalls.some((text) => String(text).includes('Pending records: 3'))).toBe(true);
  expect(textCalls).toContain('3/6');
});

test('Both Groups PDF shows all 8 subjects and all scoped chapters', () => {
  downloadSolvedQuestionsPdf([
    {
      studentId: 'UMP5001',
      studentName: 'Both Groups Student',
      batch: 'After Result Batch 1',
      group: 'Both Groups',
      status: 'not_submitted',
      applicableSubjects: ['Accounts', 'Law', 'DT', 'GST', 'Costing', 'Audit', 'FM', 'SM'],
      submittedSubjects: [],
      pendingSubjects: ['Accounts', 'Law', 'DT', 'GST', 'Costing', 'Audit', 'FM', 'SM'],
      exemptSubjects: [],
      totalSolved: 0,
      bySubject: {},
      sheets: [],
    },
  ], {
    fromDate: '2026-12-10',
    toDate: '2026-12-10',
    group: 'Both Groups',
    chapters: [
      { chapterId: 'G1', subject: 'DT', chapterName: 'Group 1 chapter', group: 'Group 1', expectedCount: 1, submittedCount: 0, notSubmittedCount: 1 },
      { chapterId: 'G2', subject: 'FM', chapterName: 'Group 2 chapter', group: 'Group 2', expectedCount: 1, submittedCount: 0, notSubmittedCount: 1 },
    ],
  });

  const reportTable = autoTable.mock.calls[0][1];
  expect(reportTable.head[0].slice(5, 13)).toEqual(['Acc', 'Law', 'DT', 'GST', 'Cost', 'Audit', 'FM', 'SM']);
  expect(reportTable.body[0].slice(5, 13)).toEqual(['P', 'P', 'P', 'P', 'P', 'P', 'P', 'P']);

  const chapterTable = autoTable.mock.calls[1][1];
  expect(chapterTable.body).toHaveLength(2);
  expect(chapterTable.body.map((row) => row[1])).toEqual(['DT', 'FM']);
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
