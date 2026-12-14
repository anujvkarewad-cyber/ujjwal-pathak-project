import { apiCall } from "./backendClient";

// Mentor-only, per-student activity. These endpoints never accept a student
// session and never return the rest of the cohort roster.
export const getStudentActivity = (studentId) =>
  apiCall(
    `/api/student-dashboard/students/${encodeURIComponent(studentId)}/activity`,
  );

export const getStudentHistory = (studentId, kind, before) =>
  apiCall(
    `/api/student-dashboard/students/${encodeURIComponent(studentId)}/history/${encodeURIComponent(kind)}`,
    {
      params: {
        before: before || undefined,
        limit: 30,
      },
    },
  );
