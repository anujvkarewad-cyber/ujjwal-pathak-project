import { apiCall as backendApiCall, apiUrl, getToken } from './backendClient';

// The live day view merges current app/Mongo study logs with legacy Google
// Form responses. Reading Apps Script alone misses submissions made in the APK.
export const getTrackerDay = ({ dayIndex, batch }) =>
  backendApiCall('/api/student-dashboard/tracker-day', {
    params: { dayIndex, batch },
  });

export const getMissedTrackerReport = ({ from, to, scope }) =>
  backendApiCall('/api/student-dashboard/tracker-missed-report', {
    params: { from, to, scope },
  });

// Batch start dates + per-student tracker start overrides (mentor-editable).
export const getTrackerStartConfig = () =>
  backendApiCall('/api/student-dashboard/tracker-start-config');

export const saveTrackerStartConfig = (body) =>
  backendApiCall('/api/student-dashboard/tracker-start-config', {
    method: 'POST',
    body,
  });

// ── Leave / absent (owner spec 14-Oct-2026) ────────────────────────────────
// Students declare leave/absent from the app; the mentor sees it in the day
// view and can change or cancel it (mentor override always wins).
export const getAttendanceDay = ({ date }) =>
  backendApiCall('/api/attendance/mentor/day', { params: { date } });

export const getStudentAttendance = (studentId) =>
  backendApiCall(`/api/attendance/mentor/student/${studentId}`);

export const markMentorLeave = ({ studentId, from, to, reason }) =>
  backendApiCall('/api/attendance/mentor/leave', {
    method: 'POST',
    body: { studentId, from, to, reason },
  });

export const markMentorAbsent = ({ studentId, date, reason }) =>
  backendApiCall('/api/attendance/mentor/absent', {
    method: 'POST',
    body: { studentId, date, reason },
  });

export const cancelAttendance = ({ leaveId, studentId, date }) =>
  backendApiCall('/api/attendance/mentor/cancel', {
    method: 'POST',
    body: { leaveId, studentId, date },
  });

// ── Daily Subject-Wise Solved Questions & Practice Sheets ──────────────────
export const SOLVED_QUESTION_SUBJECTS = [
  'Accounts',
  'Law',
  'DT',
  'GST',
  'Costing',
  'Audit',
  'FM',
  'SM',
];

export const resolveMentorProofUrl = (proofUrl) => {
  const raw = String(proofUrl || '').trim();
  if (!raw) return '';
  if (raw.startsWith('https://') || raw.startsWith('http://')) return raw;
  if (raw.startsWith('/api/proof-file')) {
    const match = raw.match(/[?&]fileId=([A-Za-z0-9_-]{5,200})/);
    if (match) return `https://drive.google.com/file/d/${match[1]}/view`;
  }
  return raw;
};

// Drive "view" links are not image sources. Its public thumbnail endpoint is,
// so the profile can show a real inline preview while the link still opens the
// original file. Non-image/protected files gracefully fall back to a file card.
export const getProofPreviewUrl = (proofUrl) => {
  const resolved = resolveMentorProofUrl(proofUrl);
  if (!resolved) return '';
  try {
    const base = typeof window !== 'undefined' ? window.location.origin : 'http://localhost';
    const url = new URL(resolved, base);
    if (url.hostname === 'drive.google.com') {
      const match = url.pathname.match(/\/file\/d\/([A-Za-z0-9_-]+)/);
      const id = url.searchParams.get('id') || (match ? match[1] : '');
      if (id) return `https://drive.google.com/thumbnail?id=${encodeURIComponent(id)}&sz=w800`;
    }
    if (/\.(?:png|jpe?g|webp|gif)(?:$|[?#])/i.test(resolved)) return resolved;
  } catch {
    // Invalid/private proof URLs still remain usable as ordinary links.
  }
  return '';
};

export const getSolvedQuestionsReport = ({ from, to, batch, group, subject, chapterId }) =>
  backendApiCall('/api/student-dashboard/solved-questions-report', {
    params: { from, to, batch, group, subject, chapterId: chapterId || undefined },
  });

export const getSolvedQuestionChapters = ({ subject, batch, group } = {}) =>
  backendApiCall('/api/student-dashboard/solved-question-chapters', {
    params: {
      subject: subject || undefined,
      batch: batch || undefined,
      group: group || undefined,
    },
  });

export const createSolvedQuestionChapter = ({
  subject,
  chapterName,
  batch = 'All Batches',
  batches = undefined,
  group = 'All Groups',
  groups = undefined,
  exclusiveGroup = false,
  targetQuestions = 0,
  dueDate = '',
  questionPaperFile = undefined,
  answerKeyFile = undefined,
  answerKeyText = '',
  requireProofForAnswer = undefined,
}) =>
  backendApiCall('/api/student-dashboard/solved-question-chapters', {
    method: 'POST',
    body: {
      subject,
      chapterName,
      batch,
      ...(Array.isArray(batches) ? { batches } : {}),
      group,
      ...(Array.isArray(groups) ? { groups } : {}),
      exclusiveGroup: Boolean(exclusiveGroup),
      targetQuestions,
      dueDate,
      ...(questionPaperFile ? { questionPaperFile } : {}),
      ...(answerKeyFile ? { answerKeyFile } : {}),
      ...(answerKeyText ? { answerKeyText } : {}),
      ...(typeof requireProofForAnswer === 'boolean' ? { requireProofForAnswer } : {}),
    },
  });

export const updateSolvedQuestionChapter = ({ chapterId, ...body }) =>
  backendApiCall(`/api/student-dashboard/solved-question-chapters/${encodeURIComponent(chapterId)}`, {
    method: 'PATCH',
    body,
  });

export const openSolvedChapterMaterial = async (chapterId, role = 'question') => {
  const token = getToken();
  const res = await fetch(
    apiUrl(`/api/student-dashboard/solved-chapter-files/${encodeURIComponent(chapterId)}/${encodeURIComponent(role)}`),
    {
      method: 'GET',
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    },
  );
  if (!res.ok) {
    let msg = `Could not open ${role} file (HTTP ${res.status})`;
    try {
      const err = await res.json();
      if (err?.detail) msg = err.detail;
    } catch { /* ignore */ }
    throw new Error(msg);
  }
  const blob = await res.blob();
  const blobUrl = URL.createObjectURL(blob);
  window.open(blobUrl, '_blank', 'noopener,noreferrer');
  setTimeout(() => URL.revokeObjectURL(blobUrl), 120000);
};

export const deleteSolvedQuestionChapter = (chapterId) =>
  backendApiCall(`/api/student-dashboard/solved-question-chapters/${encodeURIComponent(chapterId)}`, {
    method: 'DELETE',
  });

export const remindSolvedQuestions = ({ studentIds, date, subject, chapterId, chapterName, message }) =>
  backendApiCall('/api/student-dashboard/solved-questions-remind', {
    method: 'POST',
    body: { studentIds, date, subject, chapterId, chapterName, message },
  });
