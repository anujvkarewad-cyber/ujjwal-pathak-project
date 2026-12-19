// Mentor test records — student test attempts synced from the UMP student app
// (MCQ tests auto-graded; paper tests with student self-evaluation marks).
import { apiCall, apiUrl, getToken } from './backendClient';

export const fetchTestHistory = (studentId) =>
  apiCall('/api/test-history', { params: studentId ? { student_id: studentId } : null });

export const fetchStudentTestHistory = (studentId) =>
  apiCall(`/api/test-history/${encodeURIComponent(studentId)}`);

// Attempts folded per test, plus each test's audience split into
// submitted / still missing. See backend routers/test_history.py.
export const fetchTestHistoryGroups = () => apiCall('/api/test-history/groups');

// Paper-test answer sheets are protected by the mentor bearer token, so a plain
// <a href> would lose auth. Fetch the blob with the same client credentials and
// open it locally, matching the existing protected chapter-material flow.
export const openTestAnswerSheet = async (rawUrl) => {
  const value = String(rawUrl || '').trim();
  if (!value) return;
  if (/^https?:\/\//i.test(value)) {
    window.open(value, '_blank', 'noopener,noreferrer');
    return;
  }

  // Open the tab synchronously inside the click handler. Opening it only after
  // fetch() resolves is blocked by Safari/iPad and other popup blockers.
  const viewer = window.open('', '_blank');
  if (!viewer) throw new Error('Please allow pop-ups to view the answer sheet.');
  try {
    try { viewer.opener = null; } catch { /* browser may make opener read-only */ }
    const token = getToken();
    const res = await fetch(apiUrl(value), {
      method: 'GET',
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) throw new Error(`Could not open answer sheet (HTTP ${res.status})`);
    const blob = await res.blob();
    const blobUrl = URL.createObjectURL(blob);
    viewer.location.href = blobUrl;
    setTimeout(() => URL.revokeObjectURL(blobUrl), 120000);
  } catch (error) {
    viewer.close();
    throw error;
  }
};

// Manual-only: ping exactly the students listed as "still missing" for one test.
// There is no scheduled/auto variant anywhere in the app - by owner decision 16-Oct-2026.
export const notifyMissingSubmissions = (testKey, message) =>
  apiCall(`/api/test-history/groups/${encodeURIComponent(testKey)}/notify`, {
    method: 'POST',
    body: message ? { message } : {},
  });

export const reopenMissingPaperUploads = (testKey) =>
  apiCall(`/api/test-history/groups/${encodeURIComponent(testKey)}/reopen-uploads`, { method: 'POST', body: {} });
