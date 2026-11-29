import { AUTH_EVENT, apiCall, apiUrl, getToken } from './backendClient';

export const getLiveQuizSettings = () => apiCall('/api/live-quiz/mentor/settings');

export const updateLiveQuizSettings = (patch) =>
  apiCall('/api/live-quiz/mentor/settings', {
    method: 'PATCH',
    body: patch,
  });

export async function parseLiveQuizPdf(
  file,
  { defaultMarks = 1, rawText = '', answerFile = null, answerRawText = '' } = {}
) {
  const token = getToken();
  if (file || answerFile) {
    const fd = new FormData();
    if (file) fd.append('file', file);
    if (answerFile) fd.append('answerFile', answerFile);
    fd.append('defaultMarks', String(defaultMarks || 1));
    if (rawText) fd.append('rawText', rawText);
    if (answerRawText) fd.append('answerRawText', answerRawText);

    const res = await fetch(apiUrl('/api/live-quiz/mentor/parse-pdf'), {
      method: 'POST',
      headers: token ? { Authorization: `Bearer ${token}` } : {},
      body: fd,
    });
    if (res.status === 401) {
      window.dispatchEvent(new CustomEvent(AUTH_EVENT));
      throw new Error('Authentication required');
    }
    const payload = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(payload?.detail || `Failed to parse PDF (HTTP ${res.status})`);
    }
    return payload;
  }

  return apiCall('/api/live-quiz/mentor/parse-pdf', {
    method: 'POST',
    body: {
      fileName: 'pasted-mcq.txt',
      rawText,
      answerRawText: answerRawText || undefined,
      defaultMarks: Number(defaultMarks) || 1,
    },
  });
}

export async function parseLiveQuizAnswerPdf(
  answerFile,
  { questions = [], rawText = '' } = {}
) {
  const token = getToken();
  if (answerFile) {
    const fd = new FormData();
    fd.append('file', answerFile);
    fd.append('questions', JSON.stringify(questions || []));
    if (rawText) fd.append('rawText', rawText);

    const res = await fetch(apiUrl('/api/live-quiz/mentor/parse-answer-pdf'), {
      method: 'POST',
      headers: token ? { Authorization: `Bearer ${token}` } : {},
      body: fd,
    });
    if (res.status === 401) {
      window.dispatchEvent(new CustomEvent(AUTH_EVENT));
      throw new Error('Authentication required');
    }
    const payload = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(payload?.detail || `Failed to parse Answer Key PDF (HTTP ${res.status})`);
    }
    return payload;
  }

  return apiCall('/api/live-quiz/mentor/parse-answer-pdf', {
    method: 'POST',
    body: {
      fileName: 'pasted-answer-key.txt',
      rawText,
      questions: questions || [],
    },
  });
}

export const listMentorLiveQuizzes = () => apiCall('/api/live-quiz/mentor/quizzes');

export const getMentorLiveQuiz = (quizId) =>
  apiCall(`/api/live-quiz/mentor/quizzes/${encodeURIComponent(quizId)}`);

export const createMentorLiveQuiz = (body) =>
  apiCall('/api/live-quiz/mentor/quizzes', {
    method: 'POST',
    body,
  });

export const patchMentorLiveQuiz = (quizId, body) =>
  apiCall(`/api/live-quiz/mentor/quizzes/${encodeURIComponent(quizId)}`, {
    method: 'PATCH',
    body,
  });

export const publishMentorLiveQuiz = (quizId, { publish = true, sendNotification = false } = {}) =>
  apiCall(`/api/live-quiz/mentor/quizzes/${encodeURIComponent(quizId)}/publish`, {
    method: 'POST',
    body: { publish, sendNotification },
  });

export const resetTestStudentAttempt = (quizId, studentId = 'UMP0000') =>
  apiCall(`/api/live-quiz/mentor/quizzes/${encodeURIComponent(quizId)}/reset-test-student`, {
    method: 'POST',
    params: { studentId },
  });

export const getMentorLiveQuizResults = (quizId) =>
  apiCall(`/api/live-quiz/mentor/quizzes/${encodeURIComponent(quizId)}/results`);

export const deleteMentorLiveQuiz = (quizId) =>
  apiCall(`/api/live-quiz/mentor/quizzes/${encodeURIComponent(quizId)}`, {
    method: 'DELETE',
  });
