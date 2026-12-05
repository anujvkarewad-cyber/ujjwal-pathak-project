import {
  apiCall as backendApiCall,
  apiUrl,
  AUTH_EVENT,
  getToken,
} from "./backendClient";

// Soft-remove flow (mentor-only): removing a student blocks app login and drops
// them from tracker views, leaderboards and pushes. Data is kept so a restore
// brings the account back intact.
export const removeStudent = (studentId, confirm = "") =>
  backendApiCall(
    `/api/student-dashboard/students/${encodeURIComponent(studentId)}/remove`,
    {
      method: "POST",
      body: { confirm },
    },
  );

export const restoreStudent = (studentId) =>
  backendApiCall(
    `/api/student-dashboard/students/${encodeURIComponent(studentId)}/restore`,
    {
      method: "POST",
    },
  );

export const getRemovedStudents = () =>
  backendApiCall("/api/student-dashboard/students/removed");

// Mentor-controlled access ON/OFF: blocks the student's app access with a
// visible reason (the original owner workflow for non-studious students).
export const setStudentAccess = (studentId, enabled, reason = "") =>
  backendApiCall(
    `/api/student-dashboard/students/${encodeURIComponent(studentId)}/access`,
    {
      method: "POST",
      body: { enabled, reason },
    },
  );

// Admin card state for the student profile (access + removal).
export const getAdminState = (studentId) =>
  backendApiCall(
    `/api/student-dashboard/students/${encodeURIComponent(studentId)}/admin-state`,
  );

// Sheet ⇄ Mongo batch drift. A student's own Profile shows the Students sheet,
// while test/notes/target/push audience comes from the app account - so a batch
// typed by hand into the sheet must be copied over deliberately, not assumed.
export const getBatchDrift = (refresh = false) =>
  backendApiCall(
    `/api/student-auth/students/batch-drift${refresh ? "?refresh=1" : ""}`,
  );

// Students whose app access is OFF (mentor blocked them). Used by the
// "Access Off" tab in the sidebar so the mentor can review and re-enable them.
export const getAccessOffStudents = ({ from, to } = {}) =>
  backendApiCall("/api/student-dashboard/students/access-off", {
    method: "GET",
    params: { from, to },
  }).then((res) => ({
    students: res.students || [],
    count: res.count || 0,
  }));

export const getAccessHistoryReport = ({ from, to } = {}) =>
  backendApiCall("/api/student-dashboard/students/access-history", {
    method: "GET",
    params: { from, to },
  });

// Daily "who was OFF at this time" notes (auto-updated on every toggle).
export const getAccessSnapshots = ({ from, to } = {}) =>
  backendApiCall("/api/student-dashboard/students/access-snapshots", {
    method: "GET",
    params: { from, to },
  });

export const captureAccessSnapshot = () =>
  backendApiCall("/api/student-dashboard/students/access-snapshots", {
    method: "POST",
  });

export const turnOnAllAccess = () =>
  backendApiCall("/api/student-dashboard/students/access-on-all", {
    method: "POST",
  });

export const downloadAccessHistoryPdf = async ({
  scope = "all",
  batch = "",
  group = "",
} = {}) => {
  const qs = new URLSearchParams();
  if (scope) qs.set("scope", scope);
  if (batch && batch !== "All Batches") qs.set("batch", batch);
  if (group && group !== "All Groups") qs.set("group", group);
  const url = apiUrl(
    `/api/student-dashboard/students/access-history.pdf${
      qs.toString() ? `?${qs.toString()}` : ""
    }`,
  );
  const token = getToken();
  const res = await fetch(url, {
    method: "GET",
    headers: {
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
  });
  if (res.status === 401) {
    if (typeof window !== "undefined") {
      window.dispatchEvent(new CustomEvent(AUTH_EVENT));
    }
    throw new Error("Session expired. Please log in again.");
  }
  if (!res.ok) {
    throw new Error(`Could not generate PDF (HTTP ${res.status}).`);
  }
  const blob = await res.blob();
  const cd = res.headers.get("Content-Disposition") || "";
  const match = cd.match(/filename="?([^";]+)"?/i);
  const filename =
    (match && match[1]) ||
    `UPM_Student_Access_History_Batch_Group_${new Date().toISOString().slice(0, 10)}.pdf`;
  const blobUrl = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = blobUrl;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(blobUrl), 5000);
  return filename;
};

export const applyBatchDrift = (studentIds) =>
  backendApiCall("/api/student-auth/students/batch-drift/apply", {
    method: "POST",
    body: { studentIds },
  });

// Create only the currently missing app accounts selected from the Students
// sheet. The browser sends Student IDs only; sheet passwords stay server-side.
export const importMissingAccounts = (studentIds) =>
  backendApiCall("/api/student-auth/students/missing-accounts/import", {
    method: "POST",
    body: { studentIds },
  });

// Progress meter for the sheet password ledger: how many active students' sheet
// cells still authenticate. Fills itself as those students sign in.
export const getCoverage = (refresh = false) =>
  backendApiCall(
    `/api/student-auth/students/password-coverage${refresh ? "?refresh=1" : ""}`,
  );

