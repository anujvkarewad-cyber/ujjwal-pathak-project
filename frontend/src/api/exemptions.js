import { apiCall } from "./backendClient";

// Subject-wise submission exemptions (set by the student's "Do you have any
// exemptions?" popup). The mentor matrix here is the source of truth for who
// submits what — and drives tomorrow's tracker block/ask decisions.
export const getExemptions = () => apiCall("/api/student-dashboard/exemptions");

export const setExemption = (studentId, subjects) =>
  apiCall(
    `/api/student-dashboard/exemptions/${encodeURIComponent(studentId)}`,
    {
      method: "PUT",
      body: { subjects },
    },
  );
