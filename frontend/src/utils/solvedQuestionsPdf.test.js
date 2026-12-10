import jsPDF from 'jspdf';
import autoTable from 'jspdf-autotable';
import { downloadSolvedQuestionsPdf } from './solvedQuestionsPdf';

jest.mock('jspdf', () => jest.fn());
jest.mock('jspdf-autotable', () => jest.fn());

function createDoc(pages = 4) {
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

test('Group 1 PDF opens with student-wise submitted work, named pending chapters, and exemptions', () => {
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
      chapterRecords: [
        { chapterId: 'A', subject: 'Accounts', chapterName: 'Accounts Ch 1', status: 'exempt', submitted: false, exempt: true },
      ],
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
          chapterId: 'SQCH-DT-4',
          count: 14,
          sheetName: 'Ch 4 — PGBP',
          proofUrl: '/api/proof-file?fileId=dtDriveFile123',
        },
      ],
      chapterRecords: [
        { chapterId: 'SQCH-DT-4', subject: 'DT', chapterName: 'Ch 4 — PGBP', status: 'submitted', submitted: true, questionsSolved: 14, submittedDate: '2026-12-10' },
        { chapterId: 'SQCH-DT-5', subject: 'DT', chapterName: 'Ch 5 — Capital Gains', status: 'pending', submitted: false },
        { chapterId: 'SQCH-ACC-1', subject: 'Accounts', chapterName: 'Accounts Ch 1 — Basics', status: 'pending', submitted: false },
        { chapterId: 'SQCH-LAW-1', subject: 'Law', chapterName: 'Law Ch 1 — Basics', status: 'pending', submitted: false },
        { chapterId: 'SQCH-GST-1', subject: 'GST', chapterName: 'GST Ch 1 — ITC', status: 'pending', submitted: false },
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
  expect(autoTable).toHaveBeenCalledTimes(2);

  const studentTable = autoTable.mock.calls[0][1];
  expect(studentTable.head[0]).toEqual([
    '#',
    'Student / ID / cohort',
    'Status / test progress',
    'Submitted work (tests / subjects / sheets - Qs or marks)',
    'Pending / not submitted',
    'Exempt subjects',
  ]);
  expect(studentTable.head[0].join(' ')).not.toMatch(/Acc|Cost|Audit|FM|SM/);

  const submitted = studentTable.body.find((row) => String(row[1]).includes('UMP1003'));
  expect(submitted[1]).toBe('Submitter\nUMP1003\nAfter Result Batch 1 · Group 1');
  expect(submitted[2]).toBe('Submitted\nNot exempt\nTests: 1/5 solved | 4 pending');
  expect(submitted[3]).toBe([
    'TOTAL: 1 subject | 14 Qs | 1 sheet',
    'DT | 14 Qs | 1 sheet',
    '  - Ch 4 — PGBP: 14 Qs (10 Dec 2026)',
  ].join('\n'));
  expect(submitted[4]).toBe([
    'PENDING CHAPTERS: 4',
    'DT | 1 chapter/test',
    '  - Ch 5 — Capital Gains',
    'Accounts | 1 chapter/test',
    '  - Accounts Ch 1 — Basics',
    'Law | 1 chapter/test',
    '  - Law Ch 1 — Basics',
    'GST | 1 chapter/test',
    '  - GST Ch 1 — ITC',
  ].join('\n'));
  expect(submitted[5]).toBe('None');

  const fullyExempt = studentTable.body.find((row) => String(row[1]).includes('UMP1002'));
  expect(fullyExempt[2]).toBe('Exempt\nFully exempt\nTests: 0/1 solved | 1 exempt');
  expect(fullyExempt[3]).toBe('No submission in selected period');
  expect(fullyExempt[4]).toBe('None');
  expect(fullyExempt[5]).toBe('EXEMPT: 4 subjects\n  - Accounts\n  - Law\n  - DT\n  - GST');

  const partial = studentTable.body.find((row) => String(row[1]).includes('UMP1001'));
  expect(partial[2]).toBe('Not Submitted\nPartially exempt');
  expect(partial[4]).toBe('PENDING SUBJECTS: 3\n  - Accounts\n  - DT\n  - GST');
  expect(partial[5]).toBe('EXEMPT: 1 subject\n  - Law');

  const textCalls = doc.text.mock.calls.map((call) => call[0]);
  expect(textCalls).toEqual(expect.arrayContaining([
    'Solved Questions - Student-wise Submission Report',
    'STUDENTS',
    'CHAPTERS / TESTS',
    'CHAP. SUBMITTED',
    'CHAP. PENDING',
    'STUDENTS SUBMITTED',
    'STUDENTS PENDING',
    'QUESTIONS SOLVED',
    'SHEETS UPLOADED',
    'Submission Sheet Details',
  ]));
  expect(textCalls.some((text) => String(text).includes('Search: UMP'))).toBe(true);
  expect(textCalls.some((text) => String(text).includes('Page 1 of 4'))).toBe(true);

  const statusCell = { raw: 'Not Submitted\nPartially exempt\nTests: 0/3 solved | 3 pending', styles: {} };
  studentTable.didParseCell({ section: 'body', column: { index: 2 }, cell: statusCell });
  expect(statusCell.styles.fillColor).toEqual([255, 228, 230]);
  expect(statusCell.styles.textColor).toEqual([190, 18, 60]);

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

test('Group 2 student-wise PDF derives submitted and pending subjects from sheet data when arrays are absent', () => {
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

  const studentTable = autoTable.mock.calls[0][1];
  const row = studentTable.body[0];
  expect(row[2]).toBe('Submitted\nPartially exempt');
  expect(row[3]).toBe([
    'TOTAL: 1 subject | 5 Qs | 1 sheet',
    'FM | 5 Qs | 1 sheet',
    '  - FM Practice Sheet: 5 Qs (10 Dec 2026)',
  ].join('\n'));
  expect(row[4]).toBe('PENDING SUBJECTS: 2\n  - Costing\n  - SM');
  expect(row[5]).toBe('EXEMPT: 1 subject\n  - Audit');
  expect(row.join(' ')).not.toMatch(/Accounts|Law|DT|GST/);
});

test('PDF groups multiple submitted sheets by subject and includes chapter records without double-counting', () => {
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
        { date: '2026-12-10', subject: 'DT', chapterId: 'DT4', count: 14, sheetName: 'Ch 4 — PGBP' },
        { date: '2026-12-10', subject: 'DT', chapterId: 'DT5', count: 10, sheetName: 'Ch 5 — Capital Gains' },
        { date: '2026-12-11', subject: 'GST', count: 8, sheetName: 'ITC Practice' },
      ],
      chapterRecords: [
        { chapterId: 'DT4', subject: 'DT', chapterName: 'Ch 4 — PGBP', status: 'submitted', submitted: true, questionsSolved: 14, submittedDate: '2026-12-10' },
      ],
    },
    {
      studentId: 'UMP3002',
      studentName: 'Chapter Only Student',
      batch: 'After Result Batch 1',
      group: 'Group 1',
      status: 'submitted',
      applicableSubjects: ['Accounts', 'Law', 'DT', 'GST'],
      exemptSubjects: [],
      totalSolved: 12,
      bySubject: { DT: 12 },
      sheets: [],
      chapterRecords: [
        { chapterId: 'DT6', subject: 'DT', chapterName: 'Ch 6 — Advance Tax', status: 'submitted', submitted: true, questionsSolved: 12, submittedDate: '2026-12-11' },
      ],
    },
  ], {
    fromDate: '2026-12-10',
    toDate: '2026-12-12',
    group: 'Group 1',
  });

  expect(autoTable).toHaveBeenCalledTimes(2);
  const studentTable = autoTable.mock.calls[0][1];
  const multiSheet = studentTable.body.find((row) => String(row[1]).includes('UMP3001'));
  const chapterOnly = studentTable.body.find((row) => String(row[1]).includes('UMP3002'));
  expect(multiSheet[3]).toBe([
    'TOTAL: 2 subjects | 32 Qs | 3 sheets',
    'DT | 24 Qs | 2 sheets',
    '  - Ch 4 — PGBP: 14 Qs (10 Dec 2026)',
    '  - Ch 5 — Capital Gains: 10 Qs (10 Dec 2026)',
    'GST | 8 Qs | 1 sheet',
    '  - ITC Practice: 8 Qs (11 Dec 2026)',
  ].join('\n'));
  expect(multiSheet[4]).toBe('PENDING SUBJECTS: 2\n  - Accounts\n  - Law');
  expect(chapterOnly[3]).toBe([
    'TOTAL: 1 subject | 12 Qs | 1 sheet',
    'DT | 12 Qs | 1 sheet',
    '  - Ch 6 — Advance Tax: 12 Qs (11 Dec 2026)',
  ].join('\n'));
});

test('Student-wise PDF shows actual test progress, not unrelated solved-question chapters', () => {
  const tests = Array.from({ length: 23 }, (_, index) => ({
    testId: `TEST-${index + 1}`,
    subject: index % 2 === 0 ? 'DT' : 'GST',
    title: `Test ${String(index + 1).padStart(2, '0')} — ${index % 2 === 0 ? 'DT' : 'GST'}`,
    chapterName: `Test ${String(index + 1).padStart(2, '0')} — ${index % 2 === 0 ? 'DT' : 'GST'}`,
    testDate: '2026-12-10',
    expectedCount: 2,
    submittedCount: index < 12 ? 1 : 0,
    notSubmittedCount: index < 12 ? 1 : 2,
    submissionRate: index < 12 ? 50 : 0,
  }));
  tests.push(
    {
      testId: 'TEST-G2', subject: 'FM', title: 'Group 2 only', group: 'Group 2',
      expectedCount: 1, submittedCount: 0, notSubmittedCount: 1, submissionRate: 0,
    },
    {
      testId: 'TEST-BOTH', subject: 'SM', title: 'Both only', group: 'Both',
      expectedCount: 1, submittedCount: 0, notSubmittedCount: 1, submissionRate: 0,
    },
  );
  const testRecords = Array.from({ length: 23 }, (_, index) => {
    const solved = index < 12;
    return {
      testId: `TEST-${index + 1}`,
      subject: index % 2 === 0 ? 'DT' : 'GST',
      title: `Test ${String(index + 1).padStart(2, '0')} — ${index % 2 === 0 ? 'DT' : 'GST'}`,
      status: solved ? 'submitted' : 'pending',
      submitted: solved,
      score: solved ? 18 : null,
      total: solved ? 25 : null,
      submittedDate: solved ? '2026-12-10' : '',
      testDate: '2026-12-10',
      questionCount: 25,
    };
  });

  downloadSolvedQuestionsPdf([
    {
      studentId: 'UMP6001',
      studentName: 'Twelve Of Twenty Three',
      batch: 'After Result Batch 1',
      group: 'Group 1',
      status: 'submitted',
      exemptionStatus: 'Not exempt',
      exemptSubjects: [],
      applicableSubjects: ['Accounts', 'Law', 'DT', 'GST'],
      submittedSubjects: ['DT', 'GST'],
      pendingSubjects: [],
      totalSolved: 60,
      bySubject: { DT: 30, GST: 30 },
      sheets: [],
      // A student can have 6 solved-question chapters and still owe 11 mentor tests.
      chapterRecords: testRecords.slice(0, 6).map((test) => ({
        chapterId: `CHAPTER-${test.testId}`,
        subject: test.subject,
        chapterName: test.title,
        status: test.status,
        submitted: test.submitted,
        questionsSolved: test.submitted ? 10 : 0,
        submittedDate: test.submittedDate,
      })),
      testRecords,
    },
    {
      studentId: 'UMP6002',
      studentName: 'Exempt From These Tests',
      batch: 'After Result Batch 1',
      group: 'Group 1',
      status: 'exempt',
      exemptionStatus: 'Fully exempt',
      exemptSubjects: ['Accounts', 'Law', 'DT', 'GST'],
      applicableSubjects: ['Accounts', 'Law', 'DT', 'GST'],
      submittedSubjects: [],
      pendingSubjects: [],
      totalSolved: 0,
      bySubject: {},
      sheets: [],
      testRecords: [],
      chapterRecords: [
        { chapterId: 'OLD', subject: 'DT', chapterName: 'Old chapter', status: 'pending', submitted: false },
      ],
    },
  ], {
    fromDate: '2026-12-10',
    toDate: '2026-12-20',
    batch: 'After Result Batch 1',
    group: 'Group 1',
    tests,
  });

  expect(autoTable).toHaveBeenCalledTimes(2);
  const studentRows = autoTable.mock.calls[0][1].body;
  const row = studentRows.find((item) => String(item[1]).includes('UMP6001'));
  const exemptRow = studentRows.find((item) => String(item[1]).includes('UMP6002'));
  expect(row[2]).toBe('Submitted\nNot exempt\nTests: 12/23 solved | 11 pending');
  expect(exemptRow[2]).toBe('Exempt\nFully exempt');
  expect(exemptRow[4]).toBe('None');
  expect(row[3]).toContain('TESTS: 12 submitted');
  expect(row[3]).toContain('Test 01 — DT — 18/25 marks (submitted 10 Dec 2026) · 25 Qs');
  expect(row[4]).toContain('PENDING TESTS: 11');
  expect(row[4]).toContain('Test 13 — DT (test 10 Dec 2026 · 25 Qs)');
  expect(row[4]).toContain('Test 23 — DT (test 10 Dec 2026 · 25 Qs)');
  expect((row[4].match(/  - Test /g) || []).length).toBe(11);
  const testTable = autoTable.mock.calls[1][1];
  expect(testTable.body).toHaveLength(23);
  expect(testTable.body.reduce((sum, item) => sum + Number(item[5]), 0)).toBe(12);
  expect(testTable.body.reduce((sum, item) => sum + Number(item[6]), 0)).toBe(11);
});

test('Chapter summary follows the student-wise table and respects Group 1 scope', () => {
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

  expect(autoTable).toHaveBeenCalledTimes(3);
  expect(autoTable.mock.calls[0][1].head[0][1]).toBe('Student / ID / cohort');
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
});

test('Both Groups student-wise PDF includes all eight pending subjects and all scoped chapters', () => {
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

  const studentTable = autoTable.mock.calls[0][1];
  expect(studentTable.body[0][4]).toBe([
    'PENDING SUBJECTS: 8',
    '  - Accounts',
    '  - Law',
    '  - DT',
    '  - GST',
    '  - Costing',
    '  - Audit',
    '  - FM',
    '  - SM',
  ].join('\n'));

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
