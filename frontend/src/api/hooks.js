// React Query hooks. All pages/components consume data via these hooks.
// Swapping to Google Apps Script requires zero changes here — only api/config.js.

import { useQuery, useMutation, useQueryClient, useInfiniteQuery } from "@tanstack/react-query";
import * as studentsApi from "./students";
import * as dashboardApi from "./dashboard";
import * as trackerApi from "./tracker";
import * as leaderboardApi from "./leaderboard";
import * as announcementsApi from "./announcements";
import * as notesApi from "./notes";
import * as reportsApi from "./reports";
import * as mentorApi from "./mentor";
import * as feedbackApi from "./feedback";
import * as studentAdminApi from "./studentAdmin";
import * as exemptionsApi from "./exemptions";
import * as studentActivityApi from "./studentActivity";

// ── Students ────────────────────────────────────────────────────────────
export const useStudents = ({ enabled = true } = {}) =>
  useQuery({
    queryKey: ["students"],
    queryFn: studentsApi.getStudents,
    enabled,
  });

export const useStudent = (id) =>
  useQuery({
    queryKey: ["student", id],
    queryFn: () => studentsApi.getStudentById(id),
    enabled: !!id,
  });

export const useStudentActivity = (id) =>
  useQuery({
    queryKey: ["student-activity", id],
    queryFn: () => studentActivityApi.getStudentActivity(id),
    enabled: !!id,
    staleTime: 30000,
  });

export const useStudentTrackerHistory = (id) =>
  useInfiniteQuery({
    queryKey: ["student-history", id, "tracker"],
    queryFn: ({ pageParam }) =>
      studentActivityApi.getStudentHistory(id, "tracker", pageParam),
    initialPageParam: null,
    getNextPageParam: (lastPage) => lastPage?.nextBefore || undefined,
    enabled: !!id,
    staleTime: 30000,
  });

export const useStudentSolvedHistory = (id) =>
  useInfiniteQuery({
    queryKey: ["student-history", id, "solved"],
    queryFn: ({ pageParam }) =>
      studentActivityApi.getStudentHistory(id, "solved", pageParam),
    initialPageParam: null,
    getNextPageParam: (lastPage) => lastPage?.nextBefore || undefined,
    enabled: !!id,
    staleTime: 30000,
  });

export const useAddMentorNote = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, note }) => studentsApi.addMentorNote(id, note),
    onSuccess: (_data, vars) => {
      qc.invalidateQueries({ queryKey: ["student", vars.id] });
    },
  });
};

export const useChangeStudentBatch = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: studentsApi.changeStudentBatch,
    onSuccess: (_data, vars) => {
      qc.invalidateQueries({ queryKey: ["student", vars.id] });
      qc.invalidateQueries({ queryKey: ["students"] });
      qc.invalidateQueries({ queryKey: ["dashboard"] });
      qc.invalidateQueries({ queryKey: ["tracker"] });
    },
  });
};

// ── Dashboard ───────────────────────────────────────────────────────────
// Cards and charts intentionally share one live backend snapshot so their
// roster, tracker source and reporting window cannot drift apart.
export const useDashboardKpis = () =>
  useQuery({ queryKey: ["dashboard", "kpis"], queryFn: dashboardApi.getKpis });

// ── Daily Tracker ───────────────────────────────────────────────────────
export const useTrackerDay = ({ dayIndex, batch }) =>
  useQuery({
    queryKey: ["tracker", dayIndex, batch],
    queryFn: () => trackerApi.getTrackerDay({ dayIndex, batch }),
    enabled: dayIndex != null,
    staleTime: 0,
    refetchInterval: 30000,
    refetchOnWindowFocus: true,
  });

export const useMissedTrackerReport = ({
  from,
  to,
  scope = "range",
  enabled = true,
}) =>
  useQuery({
    queryKey: ["tracker", "missed-report", scope, from, to],
    queryFn: () => trackerApi.getMissedTrackerReport({ from, to, scope }),
    enabled: enabled && (scope === "joined-to-date" || Boolean(from && to)),
  });

export const useSolvedQuestionsReport = ({
  from,
  to,
  batch = "All Batches",
  group = "All Groups",
  subject = "All Subjects",
  chapterId = "",
  enabled = true,
}) =>
  useQuery({
    queryKey: ["tracker", "solved-questions", from, to, batch, group, subject, chapterId],
    queryFn: () =>
      trackerApi.getSolvedQuestionsReport({ from, to, batch, group, subject, chapterId }),
    enabled: enabled && Boolean(from && to),
    staleTime: 0,
    refetchInterval: 30000,
    refetchOnWindowFocus: true,
  });

export const useCreateSolvedQuestionChapter = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: trackerApi.createSolvedQuestionChapter,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["tracker"] }),
  });
};

export const useUpdateSolvedQuestionChapter = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: trackerApi.updateSolvedQuestionChapter,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["tracker"] }),
  });
};

export const useDeleteSolvedQuestionChapter = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: trackerApi.deleteSolvedQuestionChapter,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["tracker"] }),
  });
};

export const useRemindSolvedQuestions = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: trackerApi.remindSolvedQuestions,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["tracker"] }),
  });
};

// Leave / absent self-reports for one day (mentor can cancel or override).
export const useAttendanceDay = ({ date, enabled = true }) =>
  useQuery({
    queryKey: ["tracker", "attendance", date],
    queryFn: () => trackerApi.getAttendanceDay({ date }),
    enabled: enabled && Boolean(date),
    staleTime: 15000,
  });

export const useStudentAttendance = (studentId) =>
  useQuery({
    queryKey: ["tracker", "attendance", "student", studentId],
    queryFn: () => trackerApi.getStudentAttendance(studentId),
    enabled: Boolean(studentId),
  });

const invalidateTracker = (queryClient) => {
  queryClient.invalidateQueries({ queryKey: ["tracker"] });
};

export const useMarkMentorAbsent = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: trackerApi.markMentorAbsent,
    onSuccess: () => invalidateTracker(queryClient),
  });
};

export const useMarkMentorLeave = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: trackerApi.markMentorLeave,
    onSuccess: () => invalidateTracker(queryClient),
  });
};

export const useCancelAttendance = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: trackerApi.cancelAttendance,
    onSuccess: () => invalidateTracker(queryClient),
  });
};

// ── Leaderboard ─────────────────────────────────────────────────────────
// Rank is computed server-side (composite score, unique ranks, per segment), so
// the period AND the segment are part of the query key.
export const useLeaderboard = ({
  period = "overall",
  segment = "batch",
  batch,
  group,
  attempt,
} = {}) =>
  useQuery({
    queryKey: ["leaderboard", period, segment, batch, group, attempt],
    queryFn: () =>
      leaderboardApi.getLeaderboard({ period, segment, batch, group, attempt }),
  });

// ── Announcements ───────────────────────────────────────────────────────
export const useAnnouncements = () =>
  useQuery({
    queryKey: ["announcements"],
    queryFn: announcementsApi.getAnnouncements,
  });

export const useCreateAnnouncement = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: announcementsApi.createAnnouncement,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["announcements"] });
      qc.invalidateQueries({ queryKey: ["workspace-announcements"] });
    },
  });
};

export const useTogglePinAnnouncement = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id) => announcementsApi.togglePinAnnouncement(id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["announcements"] });
      qc.invalidateQueries({ queryKey: ["workspace-announcements"] });
    },
  });
};

export const useDeleteAnnouncement = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: announcementsApi.deleteAnnouncement,
    onSuccess: async (_data, id) => {
      await qc.cancelQueries({ queryKey: ["announcements"] });
      qc.setQueryData(["announcements"], (rows = []) =>
        rows.filter((row) => row.id !== id),
      );
      qc.invalidateQueries({ queryKey: ["announcements"] });
      qc.invalidateQueries({ queryKey: ["workspace-announcements"] });
    },
  });
};

// ── Notes (PDF study material) ────────────────────────────────────────────
export const useNotes = () =>
  useQuery({ queryKey: ["notes"], queryFn: notesApi.getNotes });

export const useCreateNote = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: notesApi.createNote,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["notes"] }),
  });
};

export const useDeleteNote = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id) => notesApi.deleteNote(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["notes"] }),
  });
};

export const useUpdateNote = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, ...payload }) => notesApi.updateNote(id, payload),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["notes"] }),
  });
};

// ── Reports ─────────────────────────────────────────────────────────────
export const useBatchReport = () =>
  useQuery({
    queryKey: ["reports", "batch"],
    queryFn: reportsApi.getBatchReport,
  });
export const useStudentReport = () =>
  useQuery({
    queryKey: ["reports", "students"],
    queryFn: reportsApi.getStudentReport,
  });

// ── Mentor / Settings ───────────────────────────────────────────────────
export const useMentorProfile = () =>
  useQuery({ queryKey: ["mentor"], queryFn: mentorApi.getMentorProfile });

export const useUpdateMentorProfile = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: mentorApi.updateMentorProfile,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["mentor"] }),
  });
};

export const useNotificationSettings = () =>
  useQuery({
    queryKey: ["notifications"],
    queryFn: mentorApi.getNotificationSettings,
  });

export const useUpdateNotificationSettings = () => {
  const qc = useQueryClient();

  return useMutation({
    mutationFn: mentorApi.updateNotificationSettings,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["notifications"] }),
  });
};

// ── Feedback ─────────────────────────────────────────────

export const useSendFeedback = () => {
  return useMutation({
    mutationFn: feedbackApi.sendFeedback,
  });
};

export const useStudentFeedback = (studentId) =>
  useQuery({
    queryKey: ["feedback", studentId],
    queryFn: () => feedbackApi.getFeedback(studentId),
    enabled: !!studentId,
  });

// ── Access OFF students ─────────────────────────────────────────────────
export const useAccessOffStudents = ({ enabled = true, from, to } = {}) =>
  useQuery({
    queryKey: ["access-off-students", from, to],
    queryFn: () => studentAdminApi.getAccessOffStudents({ from, to }),
    enabled,
  });

export const useAccessHistoryReport = ({ enabled = true, from, to } = {}) =>
  useQuery({
    queryKey: ["access-history-report", from, to],
    queryFn: () => studentAdminApi.getAccessHistoryReport({ from, to }),
    enabled,
  });

export const useAccessSnapshots = ({ enabled = true, from, to } = {}) =>
  useQuery({
    queryKey: ["access-snapshots", from, to],
    queryFn: () => studentAdminApi.getAccessSnapshots({ from, to }),
    enabled,
  });

// ── Subject-wise exemptions (student popup; mentor matrix) ──────────────
export const useExemptions = ({ enabled = true } = {}) =>
  useQuery({
    queryKey: ["exemptions"],
    queryFn: exemptionsApi.getExemptions,
    enabled,
  });

export const useSetExemption = () => {
  const qc = useQueryClient();

  return useMutation({
    mutationFn: ({ studentId, subjects }) =>
      exemptionsApi.setExemption(studentId, subjects),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["exemptions"] });
    },
  });
};

export const useMarkFeedbackRead = () => {
  const qc = useQueryClient();

  return useMutation({
    mutationFn: feedbackApi.markFeedbackRead,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["feedback"] });
    },
  });
};
