import { buildSolvedQuestionsCsv } from './solvedQuestionsCsv';
import { SOLVED_QUESTION_SUBJECTS } from '@/api/tracker';

const subjects = [...SOLVED_QUESTION_SUBJECTS];

test('CSV includes pending subjects, subject-wise status, and exemption details', () => {
  const rows = [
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
      bySubject: { Accounts: 0, Law: 0, DT: 0, GST: 0 },
      expectedDays: 2,
      submittedDays: 0,
      missedDays: 2,
      leaveDays: 0,
      absentDays: 0,
      sheets: [],
    },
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
      bySubject: { Accounts: 0, Law: 0, DT: 0, GST: 0 },
      expectedDays: 2,
      submittedDays: 0,
      missedDays: 0,
      leaveDays: 0,
      absentDays: 0,
      sheets: [],
    },
  ];

  const csv = buildSolvedQuestionsCsv(rows, {
    fromDate: '2026-12-10',
    toDate: '2026-12-12',
    subjects,
  });

  expect(csv.startsWith('\uFEFF')).toBe(true);
  expect(csv).toContain('"Pending Subjects (Not Submitted)"');
  expect(csv).toContain('"Exempt Subjects"');
  expect(csv).toContain('"Exemption Status"');
  expect(csv).toContain('"DT Status"');
  expect(csv).toContain('"UMP1001","Partial Exempt"');
  expect(csv).toContain('"Partially exempt","Law","Accounts, DT, GST"');
  expect(csv).toContain('"Not Submitted","Exempt","Not Submitted","Not Submitted","Not applicable"');
  expect(csv).toContain('"UMP1002","Fully Exempt"');
  expect(csv).toContain('"Fully exempt","Accounts, Law, DT, GST",""');
});
