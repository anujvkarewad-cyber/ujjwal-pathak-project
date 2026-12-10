import { useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  Bell,
  BookOpenCheck,
  CalendarOff,
  CheckCircle2,
  Clock,
  ExternalLink,
  FileText,
  Filter,
  Lock,
  Paperclip,
  Pencil,
  PlaneTakeoff,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  ShieldOff,
  Trash2,
  X,
  XCircle,
} from 'lucide-react';
import { toast } from 'sonner';
import * as Hooks from '@/api/hooks';
import {
  SOLVED_QUESTION_SUBJECTS,
  openSolvedChapterMaterial,
  resolveMentorProofUrl,
  updateSolvedQuestionChapter,
} from '@/api/tracker';
import SheetSourceStatus from '@/components/common/SheetSourceStatus';
import { Skeleton } from '@/components/common/Skeleton';
import StudentAccessToggle from '@/components/students/StudentAccessToggle';
import { cn } from '@/utils/format';
import { TRACKER_GROUP_FILTERS } from '@/utils/studentGroup';
import { downloadSolvedQuestionsPdf } from '@/utils/solvedQuestionsPdf';

const {
  useCreateSolvedQuestionChapter,
  useDeleteSolvedQuestionChapter,
  useRemindSolvedQuestions,
  useSendFeedback,
  useSolvedQuestionsReport,
} = Hooks;

const useUpdateSolvedQuestionChapterSafe =
  Hooks.useUpdateSolvedQuestionChapter ||
  (() => ({ isPending: false, mutateAsync: updateSolvedQuestionChapter }));

const KNOWN_ENROLLMENT_BATCHES = [
  'Before Result Batch 1',
  'Before Result Batch 2',
  'After Result Batch 1',
  'After Result Batch 1 With Classes',
  'After Result Batch 2',
  'Last 25 days planner batch',
  'Super 30',
];

const CHAPTER_GROUP_CHOICES = ['Group 1', 'Group 2', 'Both'];

function canonicalChapterGroupLabel(rawGroup) {
  const b = normalizeChapterGroupBucket(rawGroup);
  if (b === 'group1') return 'Group 1';
  if (b === 'group2') return 'Group 2';
  if (b === 'both') return 'Both';
  return 'All Groups';
}

function readChapterAttachmentFile(file) {
  return new Promise((resolve, reject) => {
    if (!file) return resolve(null);
    if (file.size > 15 * 1024 * 1024) {
      return reject(new Error('File must be 15 MB or smaller (PDF, JPG, PNG, or WebP).'));
    }
    const reader = new FileReader();
    reader.onload = () => {
      const raw = String(reader.result || '');
      resolve({
        fileName: file.name || 'document.pdf',
        mimeType: file.type || 'application/pdf',
        base64: raw.includes(',') ? raw.split(',')[1] : raw,
      });
    };
    reader.onerror = () => reject(new Error('Could not read the selected file.'));
    reader.readAsDataURL(file);
  });
}

const IST_FORMATTER = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Kolkata',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
});

function isoTodayIndia() {
  const parts = Object.fromEntries(
    IST_FORMATTER.formatToParts(new Date()).map((part) => [part.type, part.value]),
  );
  return `${parts.year}-${parts.month}-${parts.day}`;
}

function shiftIsoDay(iso, deltaDays) {
  const [y, m, d] = String(iso || '').split('-').map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  dt.setUTCDate(dt.getUTCDate() + deltaDays);
  return dt.toISOString().slice(0, 10);
}

const SUBJECT_BADGE_STYLE = {
  Accounts: 'bg-blue-50 text-blue-700 border-blue-200 dark:bg-blue-500/10 dark:text-blue-300 dark:border-blue-500/30',
  Law: 'bg-violet-50 text-violet-700 border-violet-200 dark:bg-violet-500/10 dark:text-violet-300 dark:border-violet-500/30',
  DT: 'bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-500/10 dark:text-emerald-300 dark:border-emerald-500/30',
  GST: 'bg-teal-50 text-teal-700 border-teal-200 dark:bg-teal-500/10 dark:text-teal-300 dark:border-teal-500/30',
  Costing: 'bg-amber-50 text-amber-700 border-amber-200 dark:bg-amber-500/10 dark:text-amber-300 dark:border-amber-500/30',
  Audit: 'bg-indigo-50 text-indigo-700 border-indigo-200 dark:bg-indigo-500/10 dark:text-indigo-300 dark:border-indigo-500/30',
  FM: 'bg-cyan-50 text-cyan-700 border-cyan-200 dark:bg-cyan-500/10 dark:text-cyan-300 dark:border-cyan-500/30',
  SM: 'bg-fuchsia-50 text-fuchsia-700 border-fuchsia-200 dark:bg-fuchsia-500/10 dark:text-fuchsia-300 dark:border-fuchsia-500/30',
};

const GROUP_1_SUBJECTS = ['Accounts', 'Law', 'DT', 'GST'];
const GROUP_2_SUBJECTS = ['Costing', 'Audit', 'FM', 'SM'];

function normalizeChapterGroupBucket(rawGroup) {
  const value = String(rawGroup || 'All Groups').trim().toLowerCase();
  if (!value || value === 'all' || value === 'all groups') return 'all';
  if (value === 'both' || value === 'both groups') return 'both';
  if (value === 'group1' || value === 'group 1' || value === 'group i') return 'group1';
  if (value === 'group2' || value === 'group 2' || value === 'group ii') return 'group2';
  return value;
}

function subjectsForTargetGroups(selectedGroups) {
  const buckets = new Set(
    (Array.isArray(selectedGroups) && selectedGroups.length ? selectedGroups : ['All Groups']).map(
      normalizeChapterGroupBucket,
    ),
  );
  if (buckets.has('all') || buckets.has('both') || (buckets.has('group1') && buckets.has('group2'))) {
    return SOLVED_QUESTION_SUBJECTS;
  }
  if (buckets.has('group1')) return GROUP_1_SUBJECTS;
  if (buckets.has('group2')) return GROUP_2_SUBJECTS;
  return SOLVED_QUESTION_SUBJECTS;
}

function chapterBatchesList(ch) {
  if (Array.isArray(ch?.batches) && ch.batches.length > 0) {
    return ch.batches.map((b) => String(b || '').trim()).filter(Boolean);
  }
  return [String(ch?.batch || 'All Batches').trim() || 'All Batches'];
}

function chapterGroupsList(ch) {
  if (Array.isArray(ch?.groups) && ch.groups.length > 0) {
    return ch.groups.map(canonicalChapterGroupLabel);
  }
  return [canonicalChapterGroupLabel(ch?.group || 'All Groups')];
}

function chapterMatchesMentorScope(ch, activeBatch, activeGroup) {
  const reqBatch = String(activeBatch || 'All Batches').trim() || 'All Batches';
  const chapBatches = chapterBatchesList(ch);
  if (reqBatch !== 'All Batches' && reqBatch !== 'All') {
    const batchMatch = chapBatches.some(
      (b) => b === 'All Batches' || b === 'All' || b === reqBatch,
    );
    if (!batchMatch) return false;
  }
  const reqGroup = normalizeChapterGroupBucket(activeGroup);
  const chapGroupBuckets = new Set(chapterGroupsList(ch).map(normalizeChapterGroupBucket));
  if (reqGroup !== 'all' && !chapGroupBuckets.has('all') && !chapGroupBuckets.has(reqGroup)) {
    return false;
  }
  return true;
}

export default function SolvedQuestions({ scopedBatch, scopedGroup } = {}) {
  const today = useMemo(() => isoTodayIndia(), []);
  const [preset, setPreset] = useState('today');
  const [fromDate, setFromDate] = useState(today);
  const [toDate, setToDate] = useState(today);
  const [batch, setBatch] = useState(scopedBatch || 'All Batches');
  const [group, setGroup] = useState(scopedGroup || 'All Groups');
  const [subject, setSubject] = useState('All Subjects');
  const [chapterId, setChapterId] = useState('');
  const [statusFilter, setStatusFilter] = useState('all');
  const [search, setSearch] = useState('');
  const [exportingPdf, setExportingPdf] = useState(false);

  const defaultSelectedBatches = useMemo(
    () => (scopedBatch && scopedBatch !== 'All Batches' ? [scopedBatch] : ['All Batches']),
    [scopedBatch],
  );
  const defaultSelectedGroups = useMemo(
    () =>
      scopedGroup && normalizeChapterGroupBucket(scopedGroup) !== 'all'
        ? [canonicalChapterGroupLabel(scopedGroup)]
        : ['All Groups'],
    [scopedGroup],
  );

  const [createChapterOpen, setCreateChapterOpen] = useState(false);
  const [editingChapterId, setEditingChapterId] = useState('');
  const [newChapterSubject, setNewChapterSubject] = useState('DT');
  const [newChapterName, setNewChapterName] = useState('');
  const [selectedBatches, setSelectedBatches] = useState(defaultSelectedBatches);
  const [selectedGroups, setSelectedGroups] = useState(defaultSelectedGroups);
  const [newChapterTarget, setNewChapterTarget] = useState('25');
  const [newChapterDue, setNewChapterDue] = useState('');
  const [qpFile, setQpFile] = useState(null);
  const [existingQpName, setExistingQpName] = useState('');
  const [clearQp, setClearQp] = useState(false);
  const [akFile, setAkFile] = useState(null);
  const [existingAkName, setExistingAkName] = useState('');
  const [clearAk, setClearAk] = useState(false);
  const [answerKeyText, setAnswerKeyText] = useState('');
  const [requireProofForAnswer, setRequireProofForAnswer] = useState(true);
  const [savingChapter, setSavingChapter] = useState(false);
  const qpInputRef = useRef(null);
  const akInputRef = useRef(null);

  const [remindModalOpen, setRemindModalOpen] = useState(false);
  const [remindTargets, setRemindTargets] = useState([]);
  const [remindMessage, setRemindMessage] = useState('');

  const [feedbackStudent, setFeedbackStudent] = useState(null);
  const [feedbackText, setFeedbackText] = useState('');

  const effectiveBatch = scopedBatch || batch;
  const effectiveGroup = scopedGroup || group;

  const createSubjectOptions = useMemo(
    () => subjectsForTargetGroups(selectedGroups),
    [selectedGroups],
  );

  useEffect(() => {
    if (!editingChapterId) {
      setSelectedBatches(
        effectiveBatch && effectiveBatch !== 'All Batches' ? [effectiveBatch] : ['All Batches'],
      );
    }
  }, [effectiveBatch, editingChapterId]);

  useEffect(() => {
    if (!editingChapterId) {
      setSelectedGroups(
        effectiveGroup && normalizeChapterGroupBucket(effectiveGroup) !== 'all'
          ? [canonicalChapterGroupLabel(effectiveGroup)]
          : ['All Groups'],
      );
    }
  }, [effectiveGroup, editingChapterId]);

  useEffect(() => {
    setChapterId('');
  }, [effectiveBatch, effectiveGroup]);

  useEffect(() => {
    if (!createSubjectOptions.includes(newChapterSubject)) {
      setNewChapterSubject(createSubjectOptions[0] || 'DT');
    }
  }, [createSubjectOptions, newChapterSubject]);

  const {
    data,
    isLoading,
    isFetching,
    error,
    refetch,
  } = useSolvedQuestionsReport({
    from: fromDate,
    to: toDate,
    batch: effectiveBatch,
    group: effectiveGroup,
    subject,
    chapterId,
  });

  const createChapterMutation = useCreateSolvedQuestionChapter();
  const updateChapterMutation = useUpdateSolvedQuestionChapterSafe();
  const deleteChapterMutation = useDeleteSolvedQuestionChapter();
  const remindMutation = useRemindSolvedQuestions();
  const sendFeedbackMutation = useSendFeedback();

  const selectableBatchChoices = useMemo(() => {
    const merged = [...KNOWN_ENROLLMENT_BATCHES];
    (data?.batches || []).forEach((b) => {
      const clean = String(b || '').trim();
      if (
        clean &&
        !['all', 'all batches', 'unassigned', 'workbook review'].includes(clean.toLowerCase()) &&
        !merged.includes(clean)
      ) {
        merged.push(clean);
      }
    });
    if (
      effectiveBatch &&
      !['all', 'all batches', 'unassigned'].includes(effectiveBatch.toLowerCase()) &&
      !merged.includes(effectiveBatch)
    ) {
      merged.push(effectiveBatch);
    }
    return merged;
  }, [data?.batches, effectiveBatch]);

  const toggleTargetBatch = (batchName) => {
    if (batchName === 'All Batches') {
      setSelectedBatches(['All Batches']);
      return;
    }
    setSelectedBatches((prev) => {
      const base = prev.filter((b) => b !== 'All Batches');
      if (base.includes(batchName)) {
        const next = base.filter((b) => b !== batchName);
        return next.length ? next : ['All Batches'];
      }
      return [...base, batchName];
    });
  };

  const toggleTargetGroup = (groupName) => {
    if (groupName === 'All Groups') {
      setSelectedGroups(['All Groups']);
      return;
    }
    setSelectedGroups((prev) => {
      const base = prev.filter((g) => g !== 'All Groups');
      if (base.includes(groupName)) {
        const next = base.filter((g) => g !== groupName);
        return next.length ? next : ['All Groups'];
      }
      const next = [...base, groupName];
      if (CHAPTER_GROUP_CHOICES.every((g) => next.includes(g))) {
        return ['All Groups'];
      }
      return next;
    });
  };

  const selectedCohortSummaryLabel = useMemo(() => {
    const bLabel = selectedBatches.includes('All Batches')
      ? 'All Batches'
      : selectedBatches.length === 1
        ? selectedBatches[0]
        : `${selectedBatches.length} Batches (${selectedBatches.join(', ')})`;
    const gLabel = selectedGroups.includes('All Groups')
      ? 'All Groups'
      : selectedGroups.join(' + ');
    return `${bLabel} · ${gLabel}`;
  }, [selectedBatches, selectedGroups]);

  const resetChapterForm = () => {
    setEditingChapterId('');
    setNewChapterName('');
    setNewChapterTarget('25');
    setNewChapterDue('');
    setQpFile(null);
    setExistingQpName('');
    setClearQp(false);
    setAkFile(null);
    setExistingAkName('');
    setClearAk(false);
    setAnswerKeyText('');
    setRequireProofForAnswer(true);
    setSelectedBatches(
      effectiveBatch && effectiveBatch !== 'All Batches' ? [effectiveBatch] : ['All Batches'],
    );
    setSelectedGroups(
      effectiveGroup && normalizeChapterGroupBucket(effectiveGroup) !== 'all'
        ? [canonicalChapterGroupLabel(effectiveGroup)]
        : ['All Groups'],
    );
  };

  const startEditChapter = (ch) => {
    setEditingChapterId(ch.chapterId);
    setNewChapterSubject(ch.subject || 'DT');
    setNewChapterName(ch.chapterName || '');
    setSelectedBatches(chapterBatchesList(ch));
    setSelectedGroups(chapterGroupsList(ch));
    setNewChapterTarget(String(ch.targetQuestions ?? 25));
    setNewChapterDue(ch.dueDate || '');
    setQpFile(null);
    setExistingQpName(ch.questionPaperFileName || (ch.hasQuestionPaper ? 'Question paper attached' : ''));
    setClearQp(false);
    setAkFile(null);
    setExistingAkName(ch.answerKeyFileName || (ch.answerKeyFileId ? 'Answer key attached' : ''));
    setClearAk(false);
    setAnswerKeyText(ch.answerKeyText || '');
    setRequireProofForAnswer(ch.requireProofForAnswer !== false);
    setCreateChapterOpen(true);
  };

  const chapters = useMemo(
    () =>
      (data?.chapters || []).filter((ch) =>
        chapterMatchesMentorScope(ch, effectiveBatch, effectiveGroup),
      ),
    [data?.chapters, effectiveBatch, effectiveGroup],
  );
  const filteredChapters = useMemo(
    () =>
      subject === 'All Subjects'
        ? chapters
        : chapters.filter((c) => c.subject === subject),
    [chapters, subject],
  );
  const selectedChapter =
    (data?.selectedChapter &&
      chapterMatchesMentorScope(data.selectedChapter, effectiveBatch, effectiveGroup) &&
      data.selectedChapter) ||
    chapters.find((c) => c.chapterId === chapterId) ||
    null;

  const handleCreateChapter = async (e) => {
    e.preventDefault();
    const cleanName = newChapterName.trim();
    if (!cleanName) {
      toast.error('Enter a chapter name first.');
      return;
    }
    if (!selectedBatches.length || !selectedGroups.length) {
      toast.error('Select at least one target batch and group.');
      return;
    }
    setSavingChapter(true);
    try {
      const encodedQp = qpFile ? await readChapterAttachmentFile(qpFile) : undefined;
      const encodedAk = akFile ? await readChapterAttachmentFile(akFile) : undefined;
      const batchSummary = selectedBatches.includes('All Batches')
        ? 'All Batches'
        : selectedBatches.length === 1
          ? selectedBatches[0]
          : `${selectedBatches.length} Batches`;
      const groupSummary = selectedGroups.includes('All Groups')
        ? 'All Groups'
        : selectedGroups.length === 1
          ? selectedGroups[0]
          : selectedGroups.join(' + ');
      const isExclusive = batchSummary !== 'All Batches' || groupSummary !== 'All Groups';

      if (editingChapterId) {
        const updatePayload = {
          chapterId: editingChapterId,
          subject: newChapterSubject,
          chapterName: cleanName,
          batch: batchSummary,
          batches: selectedBatches,
          group: groupSummary,
          groups: selectedGroups,
          exclusiveGroup: isExclusive,
          targetQuestions: Math.max(0, Number(newChapterTarget) || 0),
          dueDate: newChapterDue || '',
          answerKeyText: answerKeyText.trim(),
          requireProofForAnswer,
          ...(encodedQp ? { questionPaperFile: encodedQp } : {}),
          ...(clearQp && !encodedQp ? { clearQuestionPaper: true } : {}),
          ...(encodedAk ? { answerKeyFile: encodedAk } : {}),
          ...(clearAk && !encodedAk ? { clearAnswerKey: true } : {}),
        };
        const res = updateChapterMutation
          ? await updateChapterMutation.mutateAsync(updatePayload)
          : await updateSolvedQuestionChapter(updatePayload);
        const updated = res?.chapter;
        toast.success(
          `Updated chapter: ${updated?.subject || newChapterSubject} — ${updated?.chapterName || cleanName}`,
        );
        resetChapterForm();
        setCreateChapterOpen(false);
        refetch?.();
        return;
      }

      const res = await createChapterMutation.mutateAsync({
        subject: newChapterSubject,
        chapterName: cleanName,
        batch: batchSummary,
        batches: selectedBatches,
        group: groupSummary,
        groups: selectedGroups,
        exclusiveGroup: isExclusive,
        targetQuestions: Math.max(0, Number(newChapterTarget) || 0),
        dueDate: newChapterDue || '',
        ...(encodedQp ? { questionPaperFile: encodedQp } : {}),
        ...(encodedAk ? { answerKeyFile: encodedAk } : {}),
        ...(answerKeyText.trim() ? { answerKeyText: answerKeyText.trim() } : {}),
        ...((encodedAk || answerKeyText.trim()) ? { requireProofForAnswer } : {}),
      });
      const created = res?.chapter;
      toast.success(
        `Chapter created: ${created?.subject || newChapterSubject} — ${created?.chapterName || cleanName}`,
      );
      resetChapterForm();
      setCreateChapterOpen(false);
      if (created?.chapterId) {
        setChapterId(created.chapterId);
        setSubject(created.subject || 'All Subjects');
      }
    } catch (err) {
      toast.error(err?.message || 'Could not save chapter.');
    } finally {
      setSavingChapter(false);
    }
  };

  const handleOpenMaterial = async (cid, role) => {
    try {
      await openSolvedChapterMaterial(cid, role);
    } catch (err) {
      toast.error(err?.message || `Could not open ${role} file.`);
    }
  };

  const handleDeleteChapter = async (cid, label) => {
    try {
      await deleteChapterMutation.mutateAsync(cid);
      if (chapterId === cid) setChapterId('');
      toast.success(`Removed chapter: ${label}`);
    } catch (err) {
      toast.error(err?.message || 'Could not delete chapter.');
    }
  };

  const applyPreset = (nextPreset) => {
    setPreset(nextPreset);
    if (nextPreset === 'today') {
      setFromDate(today);
      setToDate(today);
    } else if (nextPreset === 'yesterday') {
      const y = shiftIsoDay(today, -1);
      setFromDate(y);
      setToDate(y);
    } else if (nextPreset === 'last7') {
      setFromDate(shiftIsoDay(today, -6));
      setToDate(today);
    }
  };

  const batchOptions = useMemo(() => {
    const raw = data?.batches || ['All Batches'];
    if (effectiveBatch && !raw.includes(effectiveBatch)) {
      return [...raw, effectiveBatch];
    }
    return raw;
  }, [data?.batches, effectiveBatch]);

  const expectedRows = useMemo(
    () => (data?.items || []).filter((item) => !item.notExpected),
    [data?.items],
  );

  const nonSubmittingRows = useMemo(
    () => expectedRows.filter((item) => item.status === 'not_submitted' || item.status === 'logged_other'),
    [expectedRows],
  );

  const visibleRows = useMemo(() => {
    const q = search.trim().toLowerCase();
    return expectedRows.filter((row) => {
      if (statusFilter === 'submitted' && row.status !== 'submitted') return false;
      if (statusFilter === 'not_submitted' && row.status !== 'not_submitted' && row.status !== 'logged_other') return false;
      if (statusFilter === 'excused' && !['leave', 'absent', 'exempt'].includes(row.status)) {
        return false;
      }
      if (q) {
        const hay = `${row.studentId} ${row.studentName} ${row.batch} ${row.group}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [expectedRows, statusFilter, search]);

  const summary = data?.summary || {
    expectedCount: 0,
    submittedCount: 0,
    submittedSolvedCount: 0,
    loggedOnlyCount: 0,
    notSubmittedCount: 0,
    excusedCount: 0,
    exemptCount: 0,
    submissionRate: 0,
    totalQuestionsSolved: 0,
    totalSheetsUploaded: 0,
  };

  const openBulkRemind = (targets) => {
    if (!targets.length) {
      toast.info('Everyone expected in this view has already submitted.');
      return;
    }
    setRemindTargets(targets);
    if (selectedChapter) {
      setRemindMessage(
        `Reminder: Please submit your solved questions for ${selectedChapter.subject} — ${selectedChapter.chapterName} in Solved Questions.`,
      );
    } else {
      const subjLabel = subject !== 'All Subjects' ? `${subject} ` : 'subject-wise ';
      const dateLabel = fromDate === toDate ? fromDate : `${fromDate} to ${toDate}`;
      setRemindMessage(
        `Reminder: Please submit your ${subjLabel}solved questions & practice sheet (${dateLabel}) in Solved Sheets.`,
      );
    }
    setRemindModalOpen(true);
  };

  const handleConfirmRemind = async () => {
    if (!remindTargets.length) return;
    try {
      const res = await remindMutation.mutateAsync({
        studentIds: remindTargets.map((r) => r.studentId),
        date: toDate,
        subject: selectedChapter?.subject || (subject !== 'All Subjects' ? subject : undefined),
        chapterId: selectedChapter?.chapterId || undefined,
        chapterName: selectedChapter?.chapterName || undefined,
        message: remindMessage.trim(),
      });
      toast.success(
        `Sent push + in-app reminder to ${res?.remindedCount ?? remindTargets.length} student(s).`,
      );
      setRemindModalOpen(false);
      setRemindTargets([]);
    } catch (err) {
      toast.error(err?.message || 'Could not send reminders.');
    }
  };

  const exportPdf = () => {
    if (!visibleRows.length) {
      toast.info('No rows to export.');
      return;
    }
    setExportingPdf(true);
    try {
      downloadSolvedQuestionsPdf(visibleRows, {
        fromDate,
        toDate,
        batch: effectiveBatch,
        group: effectiveGroup,
        subject,
        chapterName: selectedChapter?.chapterName || '',
        statusFilter,
        search: search.trim(),
        subjects: SOLVED_QUESTION_SUBJECTS,
        chapters: data?.chapters || [],
        tests: data?.tests || [],
      });
    } catch (err) {
      toast.error(err?.message || 'Could not generate PDF report.');
    } finally {
      setExportingPdf(false);
    }
  };

  const hasCustomFilters =
    (!scopedBatch && batch !== 'All Batches') ||
    (!scopedGroup && group !== 'All Groups') ||
    subject !== 'All Subjects' ||
    Boolean(chapterId) ||
    statusFilter !== 'all' ||
    Boolean(search.trim());

  return (
    <div className="space-y-6" data-testid="solved-questions-page">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-blue-200 dark:border-blue-500/30 bg-blue-50 dark:bg-slate-900 px-4 py-3 text-xs text-slate-700 dark:text-slate-200">
        <div className="flex items-center gap-2">
          <BookOpenCheck className="w-4 h-4 text-[#1D4ED8] shrink-0" />
          <span>
            <strong>Separate Solved Questions &amp; Chapter Tracker:</strong> Create chapter names per subject (with DT &amp; GST separate) and check chapter-wise who submitted and who has not submitted.
          </span>
        </div>
        <div className="flex items-center gap-3">
          <button
            type="button"
            data-testid="sq-open-create-chapter"
            onClick={() => {
              if (createChapterOpen) {
                resetChapterForm();
                setCreateChapterOpen(false);
              } else {
                resetChapterForm();
                setCreateChapterOpen(true);
              }
            }}
            className="inline-flex items-center gap-1.5 rounded-lg bg-[#1D4ED8] px-3.5 py-2 text-xs font-bold text-white hover:bg-[#1E40AF] transition-colors"
          >
            <Plus className="w-3.5 h-3.5" />
            {createChapterOpen ? 'Close Chapter Form' : 'Create Chapter'}
          </button>
          {!scopedBatch && (
            <Link
              to="/tracker"
              className="inline-flex items-center gap-1 font-semibold text-[#1D4ED8] hover:underline"
            >
              View Daily Study Tracker →
            </Link>
          )}
        </div>
      </div>

      {/* Mentor Chapter Creation & Chapter Selector Panel */}
      <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-5 space-y-4" data-testid="sq-chapters-panel">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h3 className="font-heading font-bold text-sm text-slate-900 dark:text-white">
              Mentor-Created Chapters — Multi-Batch Publish &amp; Submission-Locked Answer Key
            </h3>
            <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
              Create a chapter once across multiple Batches &amp; Groups, attach Question Paper + Answer Key, and unlock solutions only for students who submit.
            </p>
          </div>
          <div className="flex items-center gap-3">
            {chapterId && (
              <button
                type="button"
                onClick={() => {
                  setChapterId('');
                  setStatusFilter('all');
                }}
                className="text-xs font-semibold text-[#1D4ED8] hover:underline"
              >
                ← Back to Daily Overview
              </button>
            )}
            <button
              type="button"
              onClick={() => {
                if (createChapterOpen) {
                  resetChapterForm();
                  setCreateChapterOpen(false);
                } else {
                  resetChapterForm();
                  setCreateChapterOpen(true);
                }
              }}
              className="inline-flex items-center gap-1.5 rounded-lg bg-[#1D4ED8] px-3.5 py-2 text-xs font-bold text-white hover:bg-[#1E40AF] transition-colors"
            >
              <Plus className="w-3.5 h-3.5" />
              {createChapterOpen ? 'Close Form' : '+ Create Chapter'}
            </button>
          </div>
        </div>

        {createChapterOpen && (
          <form
            onSubmit={handleCreateChapter}
            data-testid="sq-create-chapter-form"
            className="space-y-4 rounded-xl border border-blue-200 dark:border-blue-500/30 bg-slate-50 dark:bg-slate-950 p-4"
          >
            {editingChapterId && (
              <div className="flex items-center justify-between gap-2 rounded-lg border border-amber-200 dark:border-amber-500/30 bg-amber-50 dark:bg-amber-950/30 px-3 py-2 text-xs text-amber-900 dark:text-amber-200">
                <span className="font-semibold">
                  Editing chapter — changes apply immediately to all selected batches &amp; groups.
                </span>
                <button
                  type="button"
                  onClick={() => {
                    resetChapterForm();
                    setCreateChapterOpen(false);
                  }}
                  className="inline-flex items-center gap-1 font-bold text-amber-800 dark:text-amber-200 hover:underline"
                >
                  <X className="w-3.5 h-3.5" /> Cancel Edit
                </button>
              </div>
            )}

            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 gap-3">
              <label className="space-y-1 text-xs font-semibold text-slate-600 dark:text-slate-300">
                <span>Subject (DT &amp; GST Separate)</span>
                <select
                  data-testid="sq-chapter-subject-input"
                  value={newChapterSubject}
                  onChange={(e) => setNewChapterSubject(e.target.value)}
                  className="w-full h-9 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 px-2.5 text-xs text-slate-900 dark:text-white"
                >
                  {createSubjectOptions.map((s) => (
                    <option key={s} value={s}>{s}</option>
                  ))}
                </select>
              </label>

              <label className="sm:col-span-2 space-y-1 text-xs font-semibold text-slate-600 dark:text-slate-300">
                <span>Chapter / Sheet Name</span>
                <input
                  type="text"
                  data-testid="sq-chapter-name-input"
                  placeholder="e.g. Ch 4 — Income under Head PGBP"
                  value={newChapterName}
                  onChange={(e) => setNewChapterName(e.target.value)}
                  className="w-full h-9 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 px-3 text-xs text-slate-900 dark:text-white"
                />
              </label>

              <div className="space-y-1 text-xs font-semibold text-slate-600 dark:text-slate-300">
                <span>Selected Cohort Scope</span>
                <div
                  data-testid="sq-chapter-locked-cohort"
                  className="flex h-9 items-center rounded-lg border border-blue-200 dark:border-blue-500/30 bg-blue-50 dark:bg-blue-950/40 px-2.5 text-xs font-bold text-[#1D4ED8] dark:text-blue-300 truncate"
                  title={selectedCohortSummaryLabel}
                >
                  {selectedCohortSummaryLabel}
                </div>
              </div>

              <label className="space-y-1 text-xs font-semibold text-slate-600 dark:text-slate-300">
                <span>Target Questions</span>
                <input
                  type="number"
                  min="0"
                  max="500"
                  value={newChapterTarget}
                  onChange={(e) => setNewChapterTarget(e.target.value)}
                  className="w-full h-9 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 px-2.5 text-xs text-slate-900 dark:text-white"
                />
              </label>

              <label className="space-y-1 text-xs font-semibold text-slate-600 dark:text-slate-300">
                <span>Due Date (Opt.)</span>
                <input
                  type="date"
                  value={newChapterDue}
                  onChange={(e) => setNewChapterDue(e.target.value)}
                  className="w-full h-9 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 px-2 text-xs text-slate-900 dark:text-white"
                />
              </label>
            </div>

            {/* Multi-select Batches & Groups Checkboxes */}
            <div className="grid grid-cols-1 lg:grid-cols-3 gap-3">
              <div
                className="lg:col-span-2 rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-3 space-y-2"
                data-testid="sq-chapter-batches-multiselect"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs font-bold text-slate-700 dark:text-slate-200">
                    Target Batches (Select one, multiple, or All Batches)
                  </span>
                  <label
                    data-testid="sq-batch-checkbox-all"
                    className={cn(
                      'inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-[11px] font-bold cursor-pointer transition-colors',
                      selectedBatches.includes('All Batches')
                        ? 'border-[#1D4ED8] bg-[#1D4ED8] text-white'
                        : 'border-slate-300 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 text-slate-700 dark:text-slate-300 hover:border-blue-400',
                    )}
                  >
                    <input
                      type="checkbox"
                      checked={selectedBatches.includes('All Batches')}
                      onChange={() => toggleTargetBatch('All Batches')}
                      className="sr-only"
                    />
                    All Batches
                  </label>
                </div>
                <div className="flex flex-wrap gap-2">
                  {selectableBatchChoices.map((b) => {
                    const checked =
                      !selectedBatches.includes('All Batches') && selectedBatches.includes(b);
                    return (
                      <label
                        key={b}
                        data-testid={`sq-batch-checkbox-${b}`}
                        className={cn(
                          'inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-semibold cursor-pointer transition-colors',
                          checked
                            ? 'border-[#1D4ED8] bg-blue-50 dark:bg-blue-950/60 text-[#1D4ED8] dark:text-blue-200'
                            : 'border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 text-slate-700 dark:text-slate-300 hover:border-blue-300',
                        )}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => toggleTargetBatch(b)}
                          className="h-3.5 w-3.5 rounded border-slate-300 text-[#1D4ED8] focus:ring-[#1D4ED8]"
                        />
                        <span>{b}</span>
                      </label>
                    );
                  })}
                </div>
              </div>

              <div
                className="rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-3 space-y-2"
                data-testid="sq-chapter-groups-multiselect"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs font-bold text-slate-700 dark:text-slate-200">
                    Target Groups
                  </span>
                  <label
                    data-testid="sq-group-checkbox-all"
                    className={cn(
                      'inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-[11px] font-bold cursor-pointer transition-colors',
                      selectedGroups.includes('All Groups')
                        ? 'border-[#1D4ED8] bg-[#1D4ED8] text-white'
                        : 'border-slate-300 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 text-slate-700 dark:text-slate-300 hover:border-blue-400',
                    )}
                  >
                    <input
                      type="checkbox"
                      checked={selectedGroups.includes('All Groups')}
                      onChange={() => toggleTargetGroup('All Groups')}
                      className="sr-only"
                    />
                    All Groups
                  </label>
                </div>
                <div className="flex flex-wrap gap-2">
                  {CHAPTER_GROUP_CHOICES.map((g) => {
                    const checked =
                      !selectedGroups.includes('All Groups') && selectedGroups.includes(g);
                    return (
                      <label
                        key={g}
                        data-testid={`sq-group-checkbox-${g}`}
                        className={cn(
                          'inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-semibold cursor-pointer transition-colors',
                          checked
                            ? 'border-[#1D4ED8] bg-blue-50 dark:bg-blue-950/60 text-[#1D4ED8] dark:text-blue-200'
                            : 'border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 text-slate-700 dark:text-slate-300 hover:border-blue-300',
                        )}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => toggleTargetGroup(g)}
                          className="h-3.5 w-3.5 rounded border-slate-300 text-[#1D4ED8] focus:ring-[#1D4ED8]"
                        />
                        <span>{g}</span>
                      </label>
                    );
                  })}
                </div>
              </div>
            </div>

            {/* Question Paper & Submission-Gated Answer Key Attachments */}
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
              <div className="rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-3 space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 text-xs font-bold text-slate-800 dark:text-slate-100">
                    <FileText className="w-3.5 h-3.5 text-[#1D4ED8]" />
                    <span>Question Paper / Sheet (Optional — Visible to Students)</span>
                  </div>
                  <span className="text-[10px] font-semibold text-slate-400">PDF / Image ≤ 15 MB</span>
                </div>
                <p className="text-[11px] text-slate-500 dark:text-slate-400">
                  Students in selected batches &amp; groups can open/download the question sheet anytime before submitting.
                </p>
                <div className="flex flex-wrap items-center gap-2">
                  <input
                    ref={qpInputRef}
                    type="file"
                    accept=".pdf,image/png,image/jpeg,image/webp,application/pdf"
                    data-testid="sq-chapter-qp-input"
                    onChange={(e) => {
                      const file = e.target.files?.[0] || null;
                      setQpFile(file);
                      if (file) setClearQp(false);
                    }}
                    className="block w-full text-xs text-slate-600 dark:text-slate-300 file:mr-2.5 file:rounded-lg file:border-0 file:bg-blue-50 file:px-3 file:py-1.5 file:text-xs file:font-bold file:text-[#1D4ED8] hover:file:bg-blue-100"
                  />
                  {qpFile && (
                    <div className="inline-flex items-center gap-1.5 rounded-md bg-blue-50 dark:bg-blue-950/50 px-2.5 py-1 text-[11px] font-semibold text-[#1D4ED8] dark:text-blue-200">
                      <Paperclip className="w-3 h-3" />
                      <span className="truncate max-w-[200px]">{qpFile.name}</span>
                      <button
                        type="button"
                        onClick={() => {
                          setQpFile(null);
                          if (qpInputRef.current) qpInputRef.current.value = '';
                        }}
                        className="text-slate-400 hover:text-rose-600"
                      >
                        <X className="w-3 h-3" />
                      </button>
                    </div>
                  )}
                  {!qpFile && existingQpName && !clearQp && (
                    <div className="inline-flex items-center gap-2 rounded-md bg-slate-100 dark:bg-slate-800 px-2.5 py-1 text-[11px] font-semibold text-slate-700 dark:text-slate-200">
                      <Paperclip className="w-3 h-3 text-[#1D4ED8]" />
                      <span className="truncate max-w-[180px]">{existingQpName}</span>
                      {editingChapterId && (
                        <button
                          type="button"
                          onClick={() => handleOpenMaterial(editingChapterId, 'question')}
                          className="text-[#1D4ED8] hover:underline"
                        >
                          View
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => setClearQp(true)}
                        className="text-rose-600 hover:underline"
                      >
                        Remove
                      </button>
                    </div>
                  )}
                </div>
              </div>

              <div className="rounded-lg border border-emerald-200 dark:border-emerald-500/30 bg-emerald-50/40 dark:bg-emerald-950/20 p-3 space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 text-xs font-bold text-emerald-900 dark:text-emerald-200">
                    <Lock className="w-3.5 h-3.5 text-emerald-700 dark:text-emerald-400" />
                    <span>Answer Key / Solutions (Locked Until Student Submits)</span>
                  </div>
                  <span className="text-[10px] font-semibold text-emerald-700 dark:text-emerald-400">
                    Server-enforced lock
                  </span>
                </div>
                <p className="text-[11px] text-slate-600 dark:text-slate-300">
                  Only students who submit their solved questions for this chapter will unlock and view/download this Answer Key.
                </p>
                <div className="flex flex-wrap items-center gap-2">
                  <input
                    ref={akInputRef}
                    type="file"
                    accept=".pdf,image/png,image/jpeg,image/webp,application/pdf"
                    data-testid="sq-chapter-ak-input"
                    onChange={(e) => {
                      const file = e.target.files?.[0] || null;
                      setAkFile(file);
                      if (file) setClearAk(false);
                    }}
                    className="block w-full text-xs text-slate-600 dark:text-slate-300 file:mr-2.5 file:rounded-lg file:border-0 file:bg-emerald-100 file:px-3 file:py-1.5 file:text-xs file:font-bold file:text-emerald-800 hover:file:bg-emerald-200"
                  />
                  {akFile && (
                    <div className="inline-flex items-center gap-1.5 rounded-md bg-emerald-100 dark:bg-emerald-950/60 px-2.5 py-1 text-[11px] font-semibold text-emerald-900 dark:text-emerald-200">
                      <Paperclip className="w-3 h-3" />
                      <span className="truncate max-w-[200px]">{akFile.name}</span>
                      <button
                        type="button"
                        onClick={() => {
                          setAkFile(null);
                          if (akInputRef.current) akInputRef.current.value = '';
                        }}
                        className="text-slate-500 hover:text-rose-600"
                      >
                        <X className="w-3 h-3" />
                      </button>
                    </div>
                  )}
                  {!akFile && existingAkName && !clearAk && (
                    <div className="inline-flex items-center gap-2 rounded-md bg-emerald-100/80 dark:bg-emerald-950/60 px-2.5 py-1 text-[11px] font-semibold text-emerald-900 dark:text-emerald-200">
                      <Lock className="w-3 h-3" />
                      <span className="truncate max-w-[180px]">{existingAkName}</span>
                      {editingChapterId && (
                        <button
                          type="button"
                          onClick={() => handleOpenMaterial(editingChapterId, 'answer')}
                          className="text-emerald-800 dark:text-emerald-300 hover:underline"
                        >
                          Preview
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => setClearAk(true)}
                        className="text-rose-600 hover:underline"
                      >
                        Remove
                      </button>
                    </div>
                  )}
                </div>
                <input
                  type="text"
                  data-testid="sq-chapter-ak-text-input"
                  placeholder="Optional solution notes / Drive link / key remarks (also hidden until submit)"
                  value={answerKeyText}
                  onChange={(e) => setAnswerKeyText(e.target.value)}
                  className="w-full h-8 rounded-lg border border-emerald-200 dark:border-emerald-800 bg-white dark:bg-slate-900 px-2.5 text-xs text-slate-900 dark:text-white"
                />
                <label className="inline-flex items-center gap-2 text-[11px] font-semibold text-slate-700 dark:text-slate-300 cursor-pointer">
                  <input
                    type="checkbox"
                    data-testid="sq-chapter-require-proof-checkbox"
                    checked={requireProofForAnswer}
                    onChange={(e) => setRequireProofForAnswer(e.target.checked)}
                    className="h-3.5 w-3.5 rounded border-slate-300 text-emerald-600 focus:ring-emerald-600"
                  />
                  <span>Require student to upload solved sheet photo/PDF proof to unlock Answer Key</span>
                </label>
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={() => {
                  resetChapterForm();
                  setCreateChapterOpen(false);
                }}
                className="h-9 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 px-3.5 text-xs font-semibold text-slate-700 dark:text-slate-200 hover:bg-slate-100"
              >
                Cancel
              </button>
              <button
                type="submit"
                data-testid="sq-chapter-submit-btn"
                disabled={savingChapter || createChapterMutation.isPending || Boolean(updateChapterMutation?.isPending)}
                className="h-9 rounded-lg bg-[#1D4ED8] px-5 text-xs font-bold text-white hover:bg-[#1E40AF] disabled:opacity-50"
              >
                {savingChapter || createChapterMutation.isPending || updateChapterMutation?.isPending
                  ? 'Saving…'
                  : editingChapterId
                    ? 'Update Chapter'
                    : 'Save Chapter'}
              </button>
            </div>
          </form>
        )}

        {filteredChapters.length === 0 ? (
          <div className="rounded-lg border border-dashed border-slate-200 dark:border-slate-800 px-4 py-3 text-xs text-slate-500 dark:text-slate-400">
            No chapters created yet{subject !== 'All Subjects' ? ` for ${subject}` : ''}. Click <strong>Create Chapter</strong> above so students can select the chapter and submit solved questions directly against it.
          </div>
        ) : (
          <div className="flex flex-wrap gap-2.5">
            <button
              type="button"
              onClick={() => setChapterId('')}
              className={cn(
                'rounded-xl border px-3.5 py-2.5 text-left text-xs font-semibold transition-colors',
                !chapterId
                  ? 'border-[#1D4ED8] bg-[#1D4ED8] text-white'
                  : 'border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 text-slate-700 dark:text-slate-200 hover:border-blue-300',
              )}
            >
              <div>All Daily Submissions</div>
              <div className={cn('text-[11px] mt-0.5', !chapterId ? 'text-blue-100' : 'text-slate-400')}>
                Date-wise overview
              </div>
            </button>

            {filteredChapters.map((ch) => {
              const active = chapterId === ch.chapterId;
              const batchText = chapterBatchesList(ch).join(', ');
              const groupText = chapterGroupsList(ch).join(' + ');
              return (
                <div
                  key={ch.chapterId}
                  data-testid={`sq-chapter-pill-${ch.chapterId}`}
                  className={cn(
                    'group inline-flex items-stretch rounded-xl border transition-colors overflow-hidden',
                    active
                      ? 'border-[#1D4ED8] bg-blue-50 dark:bg-blue-950/60 ring-2 ring-blue-500/20'
                      : 'border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 hover:border-blue-300',
                  )}
                >
                  <button
                    type="button"
                    onClick={() => {
                      setChapterId(active ? '' : ch.chapterId);
                      setStatusFilter('all');
                    }}
                    className="px-3.5 py-2.5 text-left"
                  >
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span
                        className={cn(
                          'px-1.5 py-0.5 rounded text-[10px] font-bold border',
                          SUBJECT_BADGE_STYLE[ch.subject] || 'bg-slate-100 text-slate-700 border-slate-200',
                        )}
                      >
                        {ch.subject}
                      </span>
                      <span className="font-bold text-xs text-slate-900 dark:text-white">
                        {ch.chapterName}
                      </span>
                      {ch.hasQuestionPaper && (
                        <span className="inline-flex items-center gap-0.5 rounded bg-blue-100 dark:bg-blue-900/50 px-1.5 py-0.5 text-[10px] font-bold text-[#1D4ED8] dark:text-blue-200">
                          <FileText className="w-2.5 h-2.5" /> QP
                        </span>
                      )}
                      {ch.hasAnswerKey && (
                        <span className="inline-flex items-center gap-0.5 rounded bg-emerald-100 dark:bg-emerald-900/50 px-1.5 py-0.5 text-[10px] font-bold text-emerald-800 dark:text-emerald-200">
                          <Lock className="w-2.5 h-2.5" /> Key
                        </span>
                      )}
                    </div>
                    <div
                      className="mt-0.5 text-[10px] font-medium text-slate-500 dark:text-slate-400 max-w-[260px] truncate"
                      title={`${batchText} · ${groupText}`}
                    >
                      {batchText} · {groupText}
                    </div>
                    <div className="mt-1 flex items-center gap-2 text-[11px]">
                      <span className="font-semibold text-emerald-600 dark:text-emerald-400">
                        {ch.submittedCount ?? 0} Done
                      </span>
                      <span className="text-slate-300 dark:text-slate-700">•</span>
                      <span className="font-semibold text-rose-600 dark:text-rose-400">
                        {ch.notSubmittedCount ?? 0} Pending
                      </span>
                      {ch.targetQuestions > 0 && (
                        <>
                          <span className="text-slate-300 dark:text-slate-700">•</span>
                          <span className="text-slate-500">Target {ch.targetQuestions} Qs</span>
                        </>
                      )}
                    </div>
                  </button>
                  <button
                    type="button"
                    title="Edit chapter cohorts or answer key"
                    data-testid={`sq-chapter-edit-${ch.chapterId}`}
                    onClick={() => startEditChapter(ch)}
                    className="px-2 border-l border-slate-100 dark:border-slate-800 text-slate-400 hover:text-[#1D4ED8] hover:bg-blue-50 dark:hover:bg-blue-950/40 transition-colors"
                  >
                    <Pencil className="w-3.5 h-3.5" />
                  </button>
                  <button
                    type="button"
                    title="Delete chapter"
                    onClick={() => handleDeleteChapter(ch.chapterId, `${ch.subject} — ${ch.chapterName}`)}
                    className="px-2 border-l border-slate-100 dark:border-slate-800 text-slate-400 hover:text-rose-600 hover:bg-rose-50 dark:hover:bg-rose-950/40 transition-colors"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              );
            })}
          </div>
        )}

        {selectedChapter && (
          <div
            data-testid="sq-selected-chapter-banner"
            className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[#1D4ED8]/30 bg-[#EFF6FF] dark:bg-blue-950/40 px-4 py-3"
          >
            <div className="space-y-1">
              <div className="text-[11px] font-bold uppercase tracking-wider text-[#1D4ED8]">
                Active Chapter Completion Filter · {selectedChapter.subject}
              </div>
              <div className="font-heading font-bold text-base text-slate-900 dark:text-white">
                {selectedChapter.chapterName}
                {selectedChapter.targetQuestions > 0 ? ` · Target ${selectedChapter.targetQuestions} Qs` : ''}
                {selectedChapter.dueDate ? ` · Due ${selectedChapter.dueDate}` : ''}
              </div>
              <div className="flex flex-wrap items-center gap-2 text-xs text-slate-600 dark:text-slate-300">
                <span>
                  Cohorts: <strong>{chapterBatchesList(selectedChapter).join(', ')}</strong> ·{' '}
                  <strong>{chapterGroupsList(selectedChapter).join(' + ')}</strong>
                </span>
                {selectedChapter.hasQuestionPaper && (
                  <button
                    type="button"
                    onClick={() => handleOpenMaterial(selectedChapter.chapterId, 'question')}
                    className="inline-flex items-center gap-1 rounded-md bg-white dark:bg-slate-900 border border-blue-200 px-2 py-0.5 text-[11px] font-bold text-[#1D4ED8] hover:bg-blue-50"
                  >
                    <FileText className="w-3 h-3" /> View Question Paper
                  </button>
                )}
                {selectedChapter.hasAnswerKey && (
                  <span className="inline-flex items-center gap-1.5">
                    {selectedChapter.answerKeyFileId && (
                      <button
                        type="button"
                        onClick={() => handleOpenMaterial(selectedChapter.chapterId, 'answer')}
                        className="inline-flex items-center gap-1 rounded-md bg-emerald-600 px-2 py-0.5 text-[11px] font-bold text-white hover:bg-emerald-700"
                      >
                        <Lock className="w-3 h-3" /> Preview Answer Key (Students unlock on submit)
                      </button>
                    )}
                    {!selectedChapter.answerKeyFileId && selectedChapter.answerKeyText && (
                      <span className="inline-flex items-center gap-1 rounded-md bg-emerald-100 text-emerald-900 px-2 py-0.5 text-[11px] font-bold">
                        <Lock className="w-3 h-3" /> Answer Key Notes Attached (Locked until submit)
                      </span>
                    )}
                  </span>
                )}
                <button
                  type="button"
                  onClick={() => startEditChapter(selectedChapter)}
                  className="inline-flex items-center gap-1 rounded-md bg-white dark:bg-slate-900 border border-slate-300 px-2 py-0.5 text-[11px] font-semibold text-slate-700 dark:text-slate-200 hover:border-blue-400"
                >
                  <Pencil className="w-3 h-3" /> Edit / Attach Key
                </button>
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                data-testid="sq-chapter-filter-submitted"
                onClick={() => setStatusFilter(statusFilter === 'submitted' ? 'all' : 'submitted')}
                className={cn(
                  'rounded-lg px-3 py-1.5 text-xs font-bold border transition-colors',
                  statusFilter === 'submitted'
                    ? 'bg-emerald-600 text-white border-emerald-600'
                    : 'bg-white dark:bg-slate-900 text-emerald-700 border-emerald-300',
                )}
              >
                Submitted ({summary.submittedSolvedCount})
              </button>
              <button
                type="button"
                data-testid="sq-chapter-filter-pending"
                onClick={() => setStatusFilter(statusFilter === 'not_submitted' ? 'all' : 'not_submitted')}
                className={cn(
                  'rounded-lg px-3 py-1.5 text-xs font-bold border transition-colors',
                  statusFilter === 'not_submitted'
                    ? 'bg-rose-600 text-white border-rose-600'
                    : 'bg-white dark:bg-slate-900 text-rose-700 border-rose-300',
                )}
              >
                Not Submitted ({summary.notSubmittedCount})
              </button>
              <button
                type="button"
                onClick={() => setStatusFilter('all')}
                className={cn(
                  'rounded-lg px-3 py-1.5 text-xs font-bold border transition-colors',
                  statusFilter === 'all'
                    ? 'bg-[#1D4ED8] text-white border-[#1D4ED8]'
                    : 'bg-white dark:bg-slate-900 text-slate-700 border-slate-300',
                )}
              >
                All ({summary.expectedCount})
              </button>
            </div>
          </div>
        )}
      </div>

      {data?.sources && <SheetSourceStatus source={data.sources} />}

      {data?.testSummary?.total > 0 && (
        <div
          className="rounded-xl border border-blue-200 dark:border-blue-500/30 bg-blue-50/60 dark:bg-blue-500/10 p-4"
          data-testid="sq-test-summary"
        >
          <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
            <div>
              <h3 className="font-heading font-bold text-sm text-slate-900 dark:text-white">
                Actual Mentor Test Progress
              </h3>
              <p className="text-[11px] text-slate-500 dark:text-slate-400">
                Published tests for the selected batch, group and subject. Pending counts exclude exempt subjects.
              </p>
            </div>
            <span className="text-[11px] font-semibold text-blue-700 dark:text-blue-300">
              {data.testSummary.submitted}/{data.testSummary.expected} submitted records
            </span>
          </div>
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
            {[
              { label: 'Tests', value: data.testSummary.total, testId: 'tests' },
              { label: 'Expected student-tests', value: data.testSummary.expected, testId: 'expected' },
              { label: 'Submitted student-tests', value: data.testSummary.submitted, testId: 'submitted' },
              { label: 'Pending student-tests', value: data.testSummary.pending, testId: 'pending' },
            ].map((card) => (
              <div
                key={card.testId}
                className="rounded-lg border border-blue-100 dark:border-blue-500/20 bg-white dark:bg-slate-900 px-3 py-2"
                data-testid={`sq-test-summary-${card.testId}`}
              >
                <div className="text-[10px] uppercase tracking-[0.14em] font-semibold text-slate-500 dark:text-slate-400">
                  {card.label}
                </div>
                <div className="mt-1 font-heading text-2xl font-bold text-blue-700 dark:text-blue-300">
                  {card.value}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* KPI Summary Strip */}
      <div className="grid grid-cols-2 lg:grid-cols-5 gap-4">
        <button
          type="button"
          onClick={() => setStatusFilter(statusFilter === 'submitted' ? 'all' : 'submitted')}
          className={cn(
            'text-left bg-white dark:bg-slate-900 border rounded-xl p-5 transition-colors',
            statusFilter === 'submitted'
              ? 'border-emerald-500 ring-2 ring-emerald-500/20'
              : 'border-slate-200 dark:border-slate-800 hover:border-emerald-300',
          )}
          data-testid="sq-kpi-submitted"
        >
          <div className="text-[11px] uppercase tracking-[0.18em] font-semibold text-slate-500 dark:text-slate-400">
            Submitted Sheets / Qs
          </div>
          <div className="mt-2 font-heading text-3xl font-bold text-emerald-600 dark:text-emerald-400">
            {isLoading ? '—' : summary.submittedSolvedCount}
          </div>
          <div className="mt-1 text-[11px] text-slate-400">
            {isLoading ? '' : `${summary.submissionRate}% solved-sheet submission rate`}
          </div>
        </button>

        <button
          type="button"
          onClick={() => setStatusFilter(statusFilter === 'not_submitted' ? 'all' : 'not_submitted')}
          className={cn(
            'text-left bg-white dark:bg-slate-900 border rounded-xl p-5 transition-colors',
            statusFilter === 'not_submitted'
              ? 'border-rose-500 ring-2 ring-rose-500/20'
              : 'border-slate-200 dark:border-slate-800 hover:border-rose-300',
          )}
          data-testid="sq-kpi-not-submitted"
        >
          <div className="text-[11px] uppercase tracking-[0.18em] font-semibold text-slate-500 dark:text-slate-400">
            Not Submitted
          </div>
          <div className="mt-2 font-heading text-3xl font-bold text-rose-600 dark:text-rose-400">
            {isLoading ? '—' : summary.notSubmittedCount}
          </div>
          <div className="mt-1 text-[11px] text-slate-400">Tap to view defaulters</div>
        </button>

        <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-5">
          <div className="text-[11px] uppercase tracking-[0.18em] font-semibold text-slate-500 dark:text-slate-400">
            Total Questions Solved
          </div>
          <div className="mt-2 font-heading text-3xl font-bold text-[#2563EB]" data-testid="sq-kpi-total-questions">
            {isLoading ? '—' : summary.totalQuestionsSolved}
          </div>
          <div className="mt-1 text-[11px] text-slate-400">
            {subject === 'All Subjects' ? 'Across all 8 CA subjects' : `In ${subject}`}
          </div>
        </div>

        <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-5">
          <div className="text-[11px] uppercase tracking-[0.18em] font-semibold text-slate-500 dark:text-slate-400">
            Sheets / Proofs Uploaded
          </div>
          <div className="mt-2 font-heading text-3xl font-bold text-indigo-600 dark:text-indigo-400" data-testid="sq-kpi-sheets">
            {isLoading ? '—' : summary.totalSheetsUploaded}
          </div>
          <div className="mt-1 text-[11px] text-slate-400">PDF &amp; photo sheets attached</div>
        </div>

        <button
          type="button"
          onClick={() => setStatusFilter(statusFilter === 'excused' ? 'all' : 'excused')}
          className={cn(
            'text-left bg-white dark:bg-slate-900 border rounded-xl p-5 transition-colors',
            statusFilter === 'excused'
              ? 'border-amber-500 ring-2 ring-amber-500/20'
              : 'border-slate-200 dark:border-slate-800 hover:border-amber-300',
          )}
        >
          <div className="text-[11px] uppercase tracking-[0.18em] font-semibold text-slate-500 dark:text-slate-400">
            Leave / Exempt
          </div>
          <div className="mt-2 font-heading text-3xl font-bold text-amber-600 dark:text-amber-400">
            {isLoading ? '—' : summary.excusedCount}
          </div>
          <div className="mt-1 text-[11px] text-slate-400">
            {isLoading ? '' : `${summary.exemptCount || 0} exempt · `}Excluded from defaulters
          </div>
        </button>
      </div>

      {/* 8-Subject Breakdown Cards (DT & GST strictly separate) */}
      <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-5">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <div className="flex items-center gap-2">
            <BookOpenCheck className="w-4 h-4 text-[#2563EB]" />
            <h3 className="font-heading font-bold text-sm text-slate-900 dark:text-white">
              Subject-Wise Solved Questions (DT &amp; GST Separate)
            </h3>
          </div>
          {subject !== 'All Subjects' && (
            <button
              type="button"
              onClick={() => setSubject('All Subjects')}
              className="text-xs font-semibold text-[#2563EB] hover:underline"
            >
              Show all 8 subjects
            </button>
          )}
        </div>
        <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-8 gap-2.5">
          {(data?.subjectTotals || SOLVED_QUESTION_SUBJECTS.map((s) => ({ subject: s, questionsSolved: 0, studentsSubmitted: 0, group: '' }))).map(
            (card) => {
              const active = subject === card.subject;
              const groupTag = card.group === 'group1' ? 'G1' : card.group === 'group2' ? 'G2' : '';
              return (
                <button
                  key={card.subject}
                  type="button"
                  data-testid={`sq-subject-card-${card.subject}`}
                  onClick={() => setSubject(active ? 'All Subjects' : card.subject)}
                  className={cn(
                    'rounded-xl border p-3 text-left transition-all',
                    active
                      ? 'border-[#2563EB] bg-blue-50/70 dark:bg-blue-500/15 ring-2 ring-blue-500/20'
                      : 'border-slate-200 dark:border-slate-800 hover:border-slate-300 dark:hover:border-slate-700',
                  )}
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="font-heading font-bold text-xs text-slate-900 dark:text-white">
                      {card.subject}
                    </span>
                    {groupTag && (
                      <span className="text-[10px] font-semibold px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-slate-500">
                        {groupTag}
                      </span>
                    )}
                  </div>
                  <div className="mt-2 font-heading text-xl font-bold text-[#2563EB]">
                    {isLoading ? '—' : card.questionsSolved}
                  </div>
                  <div className="text-[11px] text-slate-500 dark:text-slate-400">
                    {isLoading ? '' : `${card.studentsSubmitted} student${card.studentsSubmitted === 1 ? '' : 's'}`}
                  </div>
                </button>
              );
            },
          )}
        </div>
      </div>

      {error && (
        <div
          className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-200"
          role="alert"
        >
          Could not load solved questions report: {error.message || 'Please try again.'}
        </div>
      )}

      {/* Main Filter Bar + Table */}
      <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl overflow-hidden">
        <div className="p-5 border-b border-slate-200 dark:border-slate-800 space-y-4">
          <div className="flex flex-wrap items-center gap-2.5">
            <div className="inline-flex rounded-lg bg-slate-100 dark:bg-slate-800 p-1">
              {[
                ['today', 'Today'],
                ['yesterday', 'Yesterday'],
                ['last7', 'Last 7 Days'],
                ['custom', 'Custom'],
              ].map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => applyPreset(key)}
                  className={cn(
                    'px-3 py-1.5 rounded-md text-xs font-semibold transition-colors',
                    preset === key
                      ? 'bg-white dark:bg-slate-900 text-[#2563EB] shadow-sm'
                      : 'text-slate-600 dark:text-slate-300',
                  )}
                >
                  {label}
                </button>
              ))}
            </div>

            <label className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-500">
              From
              <input
                type="date"
                value={fromDate}
                max={toDate}
                onChange={(e) => {
                  setPreset('custom');
                  setFromDate(e.target.value);
                }}
                className="h-9 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 px-2.5 text-xs text-slate-700 dark:text-slate-200"
              />
            </label>
            <label className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-500">
              To
              <input
                type="date"
                value={toDate}
                min={fromDate}
                max={today}
                onChange={(e) => {
                  setPreset('custom');
                  setToDate(e.target.value);
                }}
                className="h-9 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 px-2.5 text-xs text-slate-700 dark:text-slate-200"
              />
            </label>

            <div className="ml-auto flex flex-wrap items-center gap-2">
              <button
                type="button"
                data-testid="sq-remind-defaulters"
                onClick={() => openBulkRemind(nonSubmittingRows)}
                disabled={isLoading || nonSubmittingRows.length === 0}
                className="inline-flex h-9 items-center gap-1.5 rounded-lg bg-rose-600 px-3.5 text-xs font-semibold text-white hover:bg-rose-700 disabled:opacity-50"
              >
                <Bell className="w-3.5 h-3.5" />
                Remind Non-Submitters ({nonSubmittingRows.length})
              </button>
              <button
                type="button"
                data-testid="sq-export-pdf"
                onClick={exportPdf}
                disabled={isLoading || exportingPdf || visibleRows.length === 0}
                className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-slate-200 dark:border-slate-700 px-3 text-xs font-semibold text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800 disabled:opacity-50"
              >
                <FileText className="w-3.5 h-3.5" />
                {exportingPdf ? 'Generating PDF...' : 'Export PDF'}
              </button>
              <button
                type="button"
                onClick={() => refetch()}
                disabled={isFetching}
                className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-slate-200 dark:border-slate-700 px-3 text-xs font-semibold text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800 disabled:opacity-50"
              >
                <RefreshCw className={cn('w-3.5 h-3.5', isFetching && 'animate-spin')} />
                Refresh
              </button>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <Filter className="w-4 h-4 text-slate-400" />
            <label className="flex items-center gap-1.5">
              <span className="text-xs font-semibold text-slate-500">Batch</span>
              <select
                disabled={Boolean(scopedBatch)}
                value={effectiveBatch}
                onChange={(e) => setBatch(e.target.value)}
                className="h-9 px-3 rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 text-xs text-slate-700 dark:text-slate-200"
              >
                {batchOptions.map((opt) => (
                  <option key={opt} value={opt}>
                    {opt}
                  </option>
                ))}
              </select>
            </label>

            <label className="flex items-center gap-1.5">
              <span className="text-xs font-semibold text-slate-500">Group</span>
              <select
                disabled={Boolean(scopedGroup)}
                value={effectiveGroup}
                onChange={(e) => setGroup(e.target.value)}
                className="h-9 px-3 rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 text-xs text-slate-700 dark:text-slate-200"
              >
                {TRACKER_GROUP_FILTERS.map((opt) => (
                  <option key={opt} value={opt}>
                    {opt}
                  </option>
                ))}
              </select>
            </label>

            <label className="flex items-center gap-1.5">
              <span className="text-xs font-semibold text-slate-500">Subject</span>
              <select
                data-testid="sq-subject-select"
                value={subject}
                onChange={(e) => setSubject(e.target.value)}
                className="h-9 px-3 rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 text-xs text-slate-700 dark:text-slate-200"
              >
                <option value="All Subjects">All 8 Subjects</option>
                {SOLVED_QUESTION_SUBJECTS.map((subj) => (
                  <option key={subj} value={subj}>
                    {subj}
                  </option>
                ))}
              </select>
            </label>

            <div className="inline-flex rounded-lg border border-slate-200 dark:border-slate-800 p-0.5 text-xs">
              {[
                ['all', `All (${expectedRows.length})`],
                ['not_submitted', `Not Submitted (${summary.notSubmittedCount})`],
                ['submitted', `Submitted (${summary.submittedSolvedCount})`],
                ['excused', `Leave / Exempt (${summary.excusedCount})`],
              ].map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => setStatusFilter(key)}
                  className={cn(
                    'px-2.5 py-1.5 rounded-md font-semibold transition-colors',
                    statusFilter === key
                      ? 'bg-[#2563EB] text-white'
                      : 'text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800',
                  )}
                >
                  {label}
                </button>
              ))}
            </div>

            <div className="relative ml-auto min-w-[200px]">
              <Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
              <input
                type="search"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search student or UMP ID…"
                className="h-9 w-full pl-8 pr-3 rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 text-xs text-slate-700 dark:text-slate-200 outline-none focus:border-[#2563EB]"
              />
            </div>

            {hasCustomFilters && (
              <button
                type="button"
                onClick={() => {
                  if (!scopedBatch) setBatch('All Batches');
                  if (!scopedGroup) setGroup('All Groups');
                  setSubject('All Subjects');
                  setChapterId('');
                  setStatusFilter('all');
                  setSearch('');
                }}
                className="inline-flex h-9 items-center gap-1 rounded-lg px-2.5 text-xs font-semibold text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800"
              >
                <RotateCcw className="w-3.5 h-3.5" />
                Reset
              </button>
            )}
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-[10px] uppercase tracking-[0.18em] font-semibold text-slate-500 dark:text-slate-400 bg-slate-50 dark:bg-slate-800/40 border-b border-slate-200 dark:border-slate-800">
                <th className="px-5 py-3">Student</th>
                <th className="px-5 py-3">Cohort</th>
                <th className="px-5 py-3">Status</th>
                <th className="px-5 py-3">Questions Solved</th>
                <th className="px-5 py-3">Subject-Wise Breakdown (DT &amp; GST Separate)</th>
                <th className="px-5 py-3">Uploaded Sheets / Proof</th>
                <th className="px-5 py-3">Actions</th>
              </tr>
            </thead>
            <tbody>
              {isLoading &&
                Array.from({ length: 5 }).map((_, idx) => (
                  <tr key={idx} className="border-b border-slate-100 dark:border-slate-800">
                    <td colSpan={7} className="px-5 py-3">
                      <Skeleton className="h-9 w-full" />
                    </td>
                  </tr>
                ))}

              {!isLoading &&
                visibleRows.map((row) => {
                  const activeSubjects = SOLVED_QUESTION_SUBJECTS.filter(
                    (subj) => (row.bySubject?.[subj] || 0) > 0,
                  );
                  const topicNotes = (row.sheets || []).filter(
                    (s) => s.subject !== 'Daily Proof' && s.sheetName,
                  );
                  const proofItems = (row.sheets || []).filter((s) =>
                    Boolean(resolveMentorProofUrl(s.mentorProofUrl || s.proofUrl)),
                  );
                  const testRecords = Array.isArray(row.testRecords) ? row.testRecords : [];
                  const submittedTests = testRecords.filter((test) => test.submitted).length;
                  const pendingTests = testRecords.filter((test) => !test.submitted);

                  return (
                    <tr
                      key={row.studentId}
                      data-testid={`sq-row-${row.studentId}`}
                      className="border-b border-slate-100 dark:border-slate-800 hover:bg-slate-50/60 dark:hover:bg-slate-800/40 transition-colors"
                    >
                      <td className="px-5 py-3.5">
                        <div className="font-semibold text-slate-900 dark:text-white">
                          <Link
                            to={`/students/${row.studentId}`}
                            className="hover:text-[#2563EB] underline-offset-2 hover:underline"
                          >
                            {row.studentName}
                          </Link>
                        </div>
                        <div className="text-xs text-slate-500">{row.studentId}</div>
                      </td>

                      <td className="px-5 py-3.5">
                        <div className="text-xs font-medium text-slate-700 dark:text-slate-300">
                          {row.batch}
                        </div>
                        <span className="mt-1 inline-flex rounded-full bg-slate-100 dark:bg-slate-800 px-2 py-0.5 text-[11px] font-semibold text-slate-600 dark:text-slate-300">
                          {row.group}
                        </span>
                      </td>

                      <td className="px-5 py-3.5">
                        {row.status === 'submitted' && (
                          <span className="inline-flex items-center gap-1.5 rounded-full bg-emerald-50 dark:bg-emerald-500/10 px-2.5 py-1 text-xs font-semibold text-emerald-700 dark:text-emerald-400">
                            <CheckCircle2 className="w-3.5 h-3.5" />
                            Submitted
                          </span>
                        )}
                        {row.status === 'logged_other' && (
                          <span className="inline-flex items-center gap-1.5 rounded-full bg-amber-50 dark:bg-amber-500/10 px-2.5 py-1 text-xs font-semibold text-amber-700 dark:text-amber-300">
                            <Clock className="w-3.5 h-3.5" />
                            Submitted Other Subject
                          </span>
                        )}
                        {row.status === 'not_submitted' && (
                          <span className="inline-flex items-center gap-1.5 rounded-full bg-rose-50 dark:bg-rose-500/10 px-2.5 py-1 text-xs font-semibold text-rose-700 dark:text-rose-400">
                            <XCircle className="w-3.5 h-3.5" />
                            Not Submitted
                          </span>
                        )}
                        {row.status === 'leave' && (
                          <span className="inline-flex items-center gap-1.5 rounded-full bg-blue-50 dark:bg-blue-500/10 px-2.5 py-1 text-xs font-semibold text-[#2563EB]">
                            <PlaneTakeoff className="w-3.5 h-3.5" />
                            On Leave
                          </span>
                        )}
                        {row.status === 'absent' && (
                          <span className="inline-flex items-center gap-1.5 rounded-full bg-amber-50 dark:bg-amber-500/10 px-2.5 py-1 text-xs font-semibold text-amber-700 dark:text-amber-300">
                            <CalendarOff className="w-3.5 h-3.5" />
                            Absent
                          </span>
                        )}
                        {row.status === 'exempt' && (
                          <span className="inline-flex items-center gap-1.5 rounded-full bg-violet-50 dark:bg-violet-500/10 px-2.5 py-1 text-xs font-semibold text-violet-700 dark:text-violet-300">
                            <ShieldOff className="w-3.5 h-3.5" />
                            Exempt
                          </span>
                        )}
                        {(row.exemptSubjects || []).length > 0 && (
                          <div className="mt-1 max-w-[180px] text-[11px] text-violet-600 dark:text-violet-300">
                            Exempt: {row.exemptSubjects.join(', ')}
                          </div>
                        )}
                        {data?.tests?.length > 0 && Array.isArray(row.testRecords) && (
                          <div
                            className="mt-2 max-w-[220px] text-[11px] font-semibold text-slate-600 dark:text-slate-300"
                            data-testid={`sq-row-tests-${row.studentId}`}
                          >
                            Tests: {submittedTests}/{testRecords.length} solved
                            {pendingTests.length > 0 && ` | ${pendingTests.length} pending`}
                            {pendingTests.length > 0 && (
                              <div
                                className="mt-0.5 font-normal text-rose-600 dark:text-rose-300"
                                title={pendingTests.map((test) => test.title).join(', ')}
                              >
                                {pendingTests.map((test) => test.title).join(', ')}
                              </div>
                            )}
                          </div>
                        )}
                        {fromDate !== toDate && (
                          <div className="mt-1 text-[11px] text-slate-400">
                            {row.submittedDays}/{row.expectedDays}d submitted
                          </div>
                        )}
                      </td>

                      <td className="px-5 py-3.5">
                        <div className="font-heading text-base font-bold text-slate-900 dark:text-white">
                          {row.totalSolved} Qs
                        </div>
                        <div className="text-xs text-slate-500">
                          {proofItems.length} {proofItems.length === 1 ? 'sheet' : 'sheets'}
                        </div>
                      </td>

                      <td className="px-5 py-3.5 max-w-md">
                        {activeSubjects.length > 0 ? (
                          <div className="space-y-1.5">
                            <div className="flex flex-wrap gap-1.5">
                              {activeSubjects.map((subj) => (
                                <span
                                  key={subj}
                                  className={cn(
                                    'inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-xs font-semibold',
                                    SUBJECT_BADGE_STYLE[subj] ||
                                      'bg-slate-100 text-slate-700 border-slate-200',
                                  )}
                                >
                                  <span>{subj}:</span>
                                  <span className="font-bold">{row.bySubject[subj]}</span>
                                </span>
                              ))}
                            </div>
                            {topicNotes.length > 0 && (
                              <div className="text-[11px] text-slate-500 dark:text-slate-400 truncate" title={topicNotes.map((t) => `${t.subject}: ${t.sheetName}`).join(' · ')}>
                                {topicNotes.map((t) => `${t.subject}: ${t.sheetName}`).join(' · ')}
                              </div>
                            )}
                          </div>
                        ) : (
                          <span className="text-xs text-slate-400">—</span>
                        )}
                      </td>

                      <td className="px-5 py-3.5">
                        {proofItems.length > 0 ? (
                          <div className="flex flex-wrap gap-1.5">
                            {proofItems.slice(0, 4).map((sheet, sIdx) => {
                              const href = resolveMentorProofUrl(
                                sheet.mentorProofUrl || sheet.proofUrl,
                              );
                              const label =
                                sheet.subject === 'Daily Proof'
                                  ? 'Daily Sheet'
                                  : `${sheet.subject} Sheet`;
                              return (
                                <a
                                  key={`${sheet.date}-${sheet.subject}-${sIdx}`}
                                  href={href}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="inline-flex items-center gap-1 rounded-lg bg-blue-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-blue-700"
                                >
                                  <FileText className="w-3 h-3" />
                                  {label}
                                  <ExternalLink className="w-3 h-3 opacity-80" />
                                </a>
                              );
                            })}
                          </div>
                        ) : (
                          <span className="text-xs text-slate-400">No sheet</span>
                        )}
                      </td>

                      <td className="px-5 py-3.5">
                        <div className="flex flex-wrap items-center gap-2">
                          {row.status === 'not_submitted' && (
                            <button
                              type="button"
                              onClick={() => openBulkRemind([row])}
                              className="inline-flex items-center gap-1 rounded-lg bg-rose-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-rose-700"
                            >
                              <Bell className="w-3 h-3" />
                              Remind
                            </button>
                          )}
                          <button
                            type="button"
                            onClick={() => {
                              setFeedbackStudent(row);
                              setFeedbackText('');
                            }}
                            className="inline-flex items-center rounded-lg bg-indigo-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-indigo-700"
                          >
                            Feedback
                          </button>
                          <StudentAccessToggle
                            studentId={row.studentId}
                            studentName={row.studentName}
                            enabled={row.accessEnabled !== false}
                            known
                          />
                        </div>
                      </td>
                    </tr>
                  );
                })}

              {!isLoading && visibleRows.length === 0 && (
                <tr>
                  <td colSpan={7} className="px-5 py-12 text-center">
                    <div className="font-semibold text-slate-700 dark:text-slate-200">
                      No students match these filters
                    </div>
                    <div className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                      Change the status tab, subject filter, or search text to view more students.
                    </div>
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Bulk / Single Reminder Confirmation Modal */}
      {remindModalOpen && (
        <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50 p-4">
          <div className="bg-white dark:bg-slate-900 rounded-xl shadow-xl max-w-lg w-full p-6 space-y-4">
            <h2 className="font-heading text-lg font-bold text-slate-900 dark:text-white">
              Remind {remindTargets.length} Student{remindTargets.length === 1 ? '' : 's'}
            </h2>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              Sends both a live mobile/web push notification and an in-app Mentor Reminder to{' '}
              {remindTargets.length === 1
                ? `${remindTargets[0].studentName} (${remindTargets[0].studentId})`
                : `${remindTargets.length} non-submitting students`}
              .
            </p>
            <textarea
              rows={4}
              value={remindMessage}
              onChange={(e) => setRemindMessage(e.target.value)}
              className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 p-3 text-sm text-slate-800 dark:text-slate-100 outline-none focus:border-[#2563EB]"
            />
            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setRemindModalOpen(false)}
                className="rounded-lg border border-slate-200 dark:border-slate-700 px-4 py-2 text-xs font-semibold text-slate-600 dark:text-slate-300"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={remindMutation.isPending || !remindMessage.trim()}
                onClick={handleConfirmRemind}
                className="rounded-lg bg-rose-600 px-4 py-2 text-xs font-semibold text-white hover:bg-rose-700 disabled:opacity-50"
              >
                {remindMutation.isPending ? 'Sending…' : `Send Reminder (${remindTargets.length})`}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Direct Mentor Feedback Modal */}
      {feedbackStudent && (
        <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50 p-4">
          <div className="bg-white dark:bg-slate-900 rounded-xl shadow-xl max-w-lg w-full p-6 space-y-4">
            <h2 className="font-heading text-lg font-bold text-slate-900 dark:text-white">
              Send Feedback to {feedbackStudent.studentName}
            </h2>
            <textarea
              rows={4}
              value={feedbackText}
              onChange={(e) => setFeedbackText(e.target.value)}
              placeholder="Write feedback on their solved questions or practice sheet…"
              className="w-full rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 p-3 text-sm text-slate-800 dark:text-slate-100 outline-none focus:border-[#2563EB]"
            />
            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setFeedbackStudent(null)}
                className="rounded-lg border border-slate-200 dark:border-slate-700 px-4 py-2 text-xs font-semibold text-slate-600 dark:text-slate-300"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={sendFeedbackMutation.isPending || !feedbackText.trim()}
                onClick={async () => {
                  try {
                    await sendFeedbackMutation.mutateAsync({
                      studentId: feedbackStudent.studentId,
                      message: feedbackText.trim(),
                      priority: 'Normal',
                    });
                    toast.success(`Feedback sent to ${feedbackStudent.studentName}.`);
                    setFeedbackStudent(null);
                  } catch (err) {
                    toast.error(err?.message || 'Could not send feedback.');
                  }
                }}
                className="rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-50"
              >
                {sendFeedbackMutation.isPending ? 'Sending…' : 'Send Feedback'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
