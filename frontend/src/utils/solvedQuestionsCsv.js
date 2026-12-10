import { SOLVED_QUESTION_SUBJECTS, resolveMentorProofUrl } from '@/api/tracker';

const GROUP_1_SUBJECTS = ['Accounts', 'Law', 'DT', 'GST'];
const GROUP_2_SUBJECTS = ['Costing', 'Audit', 'FM', 'SM'];

export function csvEscape(value) {
  let text = String(value ?? '');
  if (/^[=+\-@]/.test(text)) text = `'${text}`;
  return `"${text.replace(/"/g, '""')}"`;
}

function applicableSubjectsFor(row, subjects) {
  if (Array.isArray(row.applicableSubjects)) return row.applicableSubjects;
  const group = String(row.group || '').trim().toLowerCase();
  if (group.includes('both')) return subjects;
  if (/\bgroup\s*1\b|\bg1\b/.test(group)) return GROUP_1_SUBJECTS.filter((s) => subjects.includes(s));
  if (/\bgroup\s*2\b|\bg2\b/.test(group)) return GROUP_2_SUBJECTS.filter((s) => subjects.includes(s));
  return subjects;
}

function subjectStatus(row, subject, subjects) {
  const exempt = new Set(row.exemptSubjects || []);
  if (exempt.has(subject)) return 'Exempt';
  if (!applicableSubjectsFor(row, subjects).includes(subject)) return 'Not applicable';
  const count = Number(row.bySubject?.[subject] || 0);
  if (count > 0 || (row.submittedSubjects || []).includes(subject)) {
    return `Submitted (${count} Qs)`;
  }
  return 'Not Submitted';
}

function pendingSubjectsFor(row, subjects) {
  if (Array.isArray(row.pendingSubjects)) return row.pendingSubjects;
  const exempt = new Set(row.exemptSubjects || []);
  return applicableSubjectsFor(row, subjects).filter(
    (subject) => !exempt.has(subject) && !(Number(row.bySubject?.[subject] || 0) > 0),
  );
}

export function buildSolvedQuestionsCsv(rows, { fromDate, toDate, subjects = SOLVED_QUESTION_SUBJECTS } = {}) {
  const headers = [
    'Student ID',
    'Student Name',
    'Batch',
    'Group',
    'Status',
    'Exemption Status',
    'Exempt Subjects',
    'Pending Subjects (Not Submitted)',
    'Submitted Subjects',
    'Total Solved',
    ...subjects,
    ...subjects.map((subject) => `${subject} Status`),
    'Expected Days',
    'Submitted Days',
    'Missed Days',
    'Leave Days',
    'Absent Days',
    'Sheet / Topics',
    'Practice Sheet Links',
    'From Date',
    'To Date',
  ];
  const lines = [headers.map(csvEscape).join(',')];
  rows.forEach((row) => {
    const sheetNotes = (row.sheets || [])
      .filter((sheet) => sheet.sheetName)
      .map((sheet) => `${sheet.subject}: ${sheet.sheetName}`)
      .join(' | ');
    const proofLinks = Array.from(
      new Set(
        (row.sheets || [])
          .map((sheet) => resolveMentorProofUrl(sheet.mentorProofUrl || sheet.proofUrl))
          .filter(Boolean),
      ),
    ).join(' | ');
    const submittedSubjects = Array.isArray(row.submittedSubjects)
      ? row.submittedSubjects
      : subjects.filter((subject) => Number(row.bySubject?.[subject] || 0) > 0);
    const values = [
      row.studentId,
      row.studentName,
      row.batch,
      row.group,
      row.status,
      row.exemptionStatus || 'Not exempt',
      (row.exemptSubjects || []).join(', '),
      pendingSubjectsFor(row, subjects).join(', '),
      submittedSubjects.join(', '),
      row.totalSolved,
      ...subjects.map((subject) => row.bySubject?.[subject] ?? 0),
      ...subjects.map((subject) => subjectStatus(row, subject, subjects)),
      row.expectedDays ?? '',
      row.submittedDays ?? '',
      row.missedDays ?? '',
      row.leaveDays ?? '',
      row.absentDays ?? '',
      sheetNotes,
      proofLinks,
      fromDate,
      toDate,
    ];
    lines.push(values.map(csvEscape).join(','));
  });
  return `\uFEFF${lines.join('\r\n')}`;
}

export function downloadSolvedQuestionsCsv(rows, options = {}) {
  const { fromDate, toDate, subjects } = options;
  const csv = buildSolvedQuestionsCsv(rows, { fromDate, toDate, subjects });
  const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = `solved-questions-${fromDate}-to-${toDate}.csv`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}
