import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Eye,
  FileText,
  Pencil,
  Plus,
  RefreshCw,
  RotateCcw,
  Send,
  ShieldCheck,
  Trash2,
  Trophy,
  Upload,
  Users,
  Zap,
} from 'lucide-react';
import {
  createMentorLiveQuiz,
  deleteMentorLiveQuiz,
  getMentorLiveQuiz,
  getMentorLiveQuizResults,
  listMentorLiveQuizzes,
  parseLiveQuizAnswerPdf,
  parseLiveQuizPdf,
  patchMentorLiveQuiz,
  publishMentorLiveQuiz,
  resetTestStudentAttempt,
  updateLiveQuizSettings,
} from '@/api/liveQuiz';

const GROUPS = ['Group 1', 'Group 2', 'Both Groups'];
const SUBJECTS = [
  'Mixed / Daily MCQ',
  'Accounts',
  'Law',
  'DT',
  'GST',
  'Costing',
  'Audit',
  'FM',
  'SM',
];
const DURATION_PRESETS = [5, 10, 15, 20, 30, 45, 60];
const QUESTION_TIMER_PRESETS = [
  { value: 0, label: 'Off (Full Quiz Timer)' },
  { value: 15, label: '15 sec / Question' },
  { value: 20, label: '20 sec / Question' },
  { value: 30, label: '30 sec / Question' },
  { value: 45, label: '45 sec / Question' },
  { value: 60, label: '60 sec (1 min) / Q' },
  { value: 90, label: '90 sec (1.5 min) / Q' },
  { value: 120, label: '120 sec (2 min) / Q' },
  { value: 180, label: '180 sec (3 min) / Q' },
];
const LOBBY_MINUTES_PRESETS = [
  { value: 0, label: 'No Lobby (Direct Start)' },
  { value: 2, label: '2 min before start' },
  { value: 5, label: '5 min before start (Default)' },
  { value: 10, label: '10 min before start' },
  { value: 15, label: '15 min before start' },
  { value: 30, label: '30 min before start' },
];
const ANSWER_RELEASE_MODES = [
  { value: 'on_quiz_end', label: 'Right when quiz timer finishes (No 30m wait)' },
  { value: 'instant_on_submit', label: 'Instant upon student submit' },
  { value: 'on_window_close', label: 'Strictly after full window closes' },
];

function toLocalDateTimeInput(dateObj) {
  const pad = (n) => String(n).padStart(2, '0');
  return `${dateObj.getFullYear()}-${pad(dateObj.getMonth() + 1)}-${pad(dateObj.getDate())}T${pad(
    dateObj.getHours()
  )}:${pad(dateObj.getMinutes())}`;
}

function defaultStartLocal() {
  const d = new Date(Date.now() + 5 * 60 * 1000);
  d.setSeconds(0, 0);
  return toLocalDateTimeInput(d);
}

function makeBlankQuestion(idx = 1, defaultMarks = 1) {
  return {
    id: `Q${idx}`,
    caseTitle: '',
    caseStudy: '',
    prompt: '',
    options: [
      { id: 'A', text: '' },
      { id: 'B', text: '' },
      { id: 'C', text: '' },
      { id: 'D', text: '' },
    ],
    correctOptionId: '',
    explanation: '',
    marks: defaultMarks,
  };
}

function formatDurationSec(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${m}m ${String(r).padStart(2, '0')}s`;
}

function formatWindowRange(startIso, endIso) {
  try {
    const s = new Date(startIso);
    const e = new Date(endIso);
    const dStr = s.toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' });
    const sTime = s.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit' });
    const eTime = e.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit' });
    return `${dStr} · ${sTime} – ${eTime}`;
  } catch {
    return `${startIso || ''} – ${endIso || ''}`;
  }
}

const PHASE_STYLES = {
  live: { label: 'LIVE NOW', cls: 'bg-emerald-50 text-emerald-700 border-emerald-200' },
  lobby: { label: 'LOBBY OPEN', cls: 'bg-blue-50 text-blue-700 border-blue-200' },
  upcoming: { label: 'SCHEDULED', cls: 'bg-indigo-50 text-indigo-700 border-indigo-200' },
  ended: { label: 'COMPLETED', cls: 'bg-slate-100 text-slate-600 border-slate-200' },
  draft: { label: 'DRAFT', cls: 'bg-amber-50 text-amber-700 border-amber-200' },
};

export default function LiveQuizStudio() {
  const initialGroupParam = useMemo(() => {
    try {
      return new URLSearchParams(window.location.search || '').get('group');
    } catch {
      return null;
    }
  }, []);
  const normalizedInitGroup = GROUPS.includes(initialGroupParam) ? initialGroupParam : 'Group 1';

  const [activeTab, setActiveTab] = useState('quizzes');
  const [quizzes, setQuizzes] = useState([]);
  const [settings, setSettings] = useState({
    rolloutMode: 'ump0000_only',
    testStudentIds: ['UMP0000'],
    defaultMaxParticipants: 300,
  });
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState(null);
  const [busyAction, setBusyAction] = useState('');

  // Composer state
  const [editingQuizId, setEditingQuizId] = useState(null);
  const [title, setTitle] = useState('');
  const [group, setGroup] = useState(normalizedInitGroup);
  const [subject, setSubject] = useState('Mixed / Daily MCQ');
  const [windowStart, setWindowStart] = useState(defaultStartLocal);
  const [durationMinutes, setDurationMinutes] = useState(30);
  const [durationManuallySet, setDurationManuallySet] = useState(false);
  const [questionTimeSeconds, setQuestionTimeSeconds] = useState(0);
  const [lobbyMinutes, setLobbyMinutes] = useState(5);
  const [answerReleaseMode, setAnswerReleaseMode] = useState('on_quiz_end');
  const [maxParticipants, setMaxParticipants] = useState(300);
  const [openCaseMap, setOpenCaseMap] = useState({});
  const [visibility, setVisibility] = useState('follow_global');
  const [defaultMarks, setDefaultMarks] = useState(1);
  const [sourceFileName, setSourceFileName] = useState('');
  const [answerFileName, setAnswerFileName] = useState('');
  const [pendingAnswerFile, setPendingAnswerFile] = useState(null);
  const [rawPasteText, setRawPasteText] = useState('');
  const [rawAnswerPasteText, setRawAnswerPasteText] = useState('');
  const [showPasteBox, setShowPasteBox] = useState(false);
  const [showAnswerPasteBox, setShowAnswerPasteBox] = useState(false);
  const [parsingPdf, setParsingPdf] = useState(false);
  const [parsingAnswerPdf, setParsingAnswerPdf] = useState(false);
  const [parseReport, setParseReport] = useState(null);
  const [questions, setQuestions] = useState([]);
  const [savingQuiz, setSavingQuiz] = useState(false);

  // Results drawer state
  const [selectedResultsQuizId, setSelectedResultsQuizId] = useState(null);
  const [resultsData, setResultsData] = useState(null);
  const [resultsLoading, setResultsLoading] = useState(false);

  const showCalmNotice = useCallback((type, message) => {
    setNotice({ type, message });
  }, []);

  const loadQuizzes = useCallback(async () => {
    setLoading(true);
    try {
      const data = await listMentorLiveQuizzes();
      setQuizzes(Array.isArray(data?.quizzes) ? data.quizzes : []);
      if (data?.settings) setSettings(data.settings);
    } catch (err) {
      showCalmNotice('error', err.message || 'Could not load Live Quizzes.');
    } finally {
      setLoading(false);
    }
  }, [showCalmNotice]);

  useEffect(() => {
    loadQuizzes();
  }, [loadQuizzes]);

  useEffect(() => {
    if (GROUPS.includes(initialGroupParam)) {
      setGroup(initialGroupParam);
    }
  }, [initialGroupParam]);

  const missingKeyCount = useMemo(
    () => questions.filter((q) => !['A', 'B', 'C', 'D'].includes(String(q.correctOptionId || '').toUpperCase())).length,
    [questions]
  );

  const totalMarks = useMemo(
    () => questions.reduce((acc, q) => acc + (Number(q.marks) || 1), 0),
    [questions]
  );

  const pacedQuestionTotalSec = useMemo(() => {
    const qSec = Math.max(0, Number(questionTimeSeconds) || 0);
    const hasCustom = questions.some((q) => Number(q.timeSeconds) > 0);
    if (qSec <= 0 && !hasCustom) return 0;
    if (questions.length === 0) return qSec;
    return questions.reduce((sum, q) => sum + (Number(q.timeSeconds) || qSec || 60), 0);
  }, [questionTimeSeconds, questions]);

  const pacedDurationMinutes = useMemo(
    () => (pacedQuestionTotalSec > 0 ? Math.max(1, Math.ceil(pacedQuestionTotalSec / 60)) : 0),
    [pacedQuestionTotalSec]
  );

  useEffect(() => {
    if (pacedDurationMinutes > 0 && !durationManuallySet) {
      setDurationMinutes(pacedDurationMinutes);
    }
  }, [pacedDurationMinutes, durationManuallySet]);

  const resetComposer = useCallback(() => {
    setEditingQuizId(null);
    setTitle('');
    setGroup(GROUPS.includes(initialGroupParam) ? initialGroupParam : 'Group 1');
    setSubject('Mixed / Daily MCQ');
    setWindowStart(defaultStartLocal());
    setDurationMinutes(30);
    setDurationManuallySet(false);
    setQuestionTimeSeconds(0);
    setLobbyMinutes(5);
    setAnswerReleaseMode('on_quiz_end');
    setMaxParticipants(settings.defaultMaxParticipants || 300);
    setVisibility('follow_global');
    setSourceFileName('');
    setAnswerFileName('');
    setPendingAnswerFile(null);
    setRawPasteText('');
    setRawAnswerPasteText('');
    setParseReport(null);
    setQuestions([]);
    setOpenCaseMap({});
  }, [initialGroupParam, settings.defaultMaxParticipants]);

  const handlePdfUpload = async (e) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    setParsingPdf(true);
    setNotice(null);
    try {
      const queuedAnswer = pendingAnswerFile;
      const res = await parseLiveQuizPdf(file, {
        defaultMarks,
        answerFile: queuedAnswer || null,
      });

      // If Mentor selected an Answer Key / Solutions PDF (e.g. "AS 2 mcq ans.pdf") in Step 1A first,
      // auto-route it into Step 1B so the next Step 1A Questions PDF pairs with it automatically!
      if (res?.detectedAsAnswerKeyPdf) {
        setPendingAnswerFile(file);
        setAnswerFileName(file.name);
        showCalmNotice(
          'success',
          `Detected Answer Key / Suggested Solutions PDF (${res?.detectedAnswerCount || ''} answers in "${file.name}") — automatically queued in Step 1B! Now upload your Questions PDF in Step 1A.`
        );
        return;
      }

      setSourceFileName(file.name);
      if (queuedAnswer) {
        setAnswerFileName(queuedAnswer.name);
        setPendingAnswerFile(null);
      }
      if (!title.trim()) {
        const cleanName = file.name.replace(/\.pdf$/i, '').replace(/[_-]+/g, ' ').trim();
        setTitle(cleanName || `Daily MCQ Live Quiz — ${new Date().toLocaleDateString('en-IN')}`);
      }
      const extracted = Array.isArray(res?.questions) ? res.questions : [];
      const missingCnt = res?.missingAnswerCount ?? extracted.filter((q) => !q.correctOptionId).length;
      setQuestions(extracted);
      setParseReport({
        fileName: file.name,
        answerFileName: queuedAnswer ? queuedAnswer.name : answerFileName,
        pageCount: res?.pageCount || 1,
        answerPageCount: res?.answerPageCount || 0,
        questionCount: extracted.length,
        matchedAnswerCount: res?.matchedAnswerCount || (extracted.length - missingCnt),
        missingCount: missingCnt,
        warnings: res?.warnings || [],
        method: res?.extractionMethod || 'deterministic',
      });
      if (extracted.length > 0) {
        if (String(res?.extractionMethod || '').startsWith('solved_questions')) {
          showCalmNotice(
            'success',
            `Auto-converted ${extracted.length} solved topic-wise question(s) from "${file.name}" into 4-option Live Quiz MCQs with answers & workings! Review below before publishing.`
          );
        } else if (missingCnt === extracted.length && !queuedAnswer) {
          showCalmNotice(
            'success',
            `Extracted ${extracted.length} MCQ(s) from "${file.name}". Now upload your separate Answer Key / Solutions PDF in Step 1B!`
          );
        } else if (missingCnt === 0) {
          showCalmNotice(
            'success',
            `Extracted ${extracted.length} MCQ(s) with all Answer Keys matched! Review below before publishing.`
          );
        } else {
          showCalmNotice(
            'success',
            `Extracted ${extracted.length} MCQ(s) (${extracted.length - missingCnt} answers matched, ${missingCnt} remaining — upload Answer PDF in Step 1B or click A/B/C/D below).`
          );
        }
      } else {
        showCalmNotice(
          'warning',
          res?.warnings?.[0] || 'Could not auto-detect standard A/B/C/D MCQs. Add or paste questions below.'
        );
      }
    } catch (err) {
      showCalmNotice('error', err.message || 'Could not parse Questions PDF.');
    } finally {
      setParsingPdf(false);
    }
  };

  const handleAnswerPdfUpload = async (e) => {
    const ansFile = e.target.files?.[0];
    e.target.value = '';
    if (!ansFile) return;

    // If Mentor selected Answer PDF before Questions PDF, queue it and auto-pair when Questions PDF is chosen!
    if (questions.length === 0) {
      setPendingAnswerFile(ansFile);
      setAnswerFileName(ansFile.name);
      showCalmNotice(
        'success',
        `Answer Key PDF "${ansFile.name}" ready! Now upload your Questions PDF in Step 1A to extract & match automatically.`
      );
      return;
    }

    setParsingAnswerPdf(true);
    setNotice(null);
    try {
      const res = await parseLiveQuizAnswerPdf(ansFile, { questions });
      setAnswerFileName(ansFile.name);
      setPendingAnswerFile(null);
      const updated = Array.isArray(res?.questions) ? res.questions : questions;
      const matchedCnt = res?.matchedAnswerCount ?? 0;
      const missingCnt = res?.missingAnswerCount ?? updated.filter((q) => !q.correctOptionId).length;
      setQuestions(updated);
      setParseReport((prev) => ({
        ...(prev || { fileName: sourceFileName || 'Questions', pageCount: 1 }),
        answerFileName: ansFile.name,
        answerPageCount: res?.answerPageCount || 1,
        questionCount: updated.length,
        matchedAnswerCount: matchedCnt,
        missingCount: missingCnt,
        warnings: res?.warnings || [],
        method: res?.extractionMethod || 'deterministic',
      }));
      if (matchedCnt > 0 && missingCnt === 0) {
        showCalmNotice(
          'success',
          `Matched all ${matchedCnt}/${updated.length} Answer Keys & Solutions from "${ansFile.name}"!`
        );
      } else if (matchedCnt > 0) {
        showCalmNotice(
          'success',
          `Matched ${matchedCnt}/${updated.length} Answer Keys from "${ansFile.name}". Please select A/B/C/D for the remaining ${missingCnt} question(s) below.`
        );
      } else {
        showCalmNotice(
          'warning',
          res?.warnings?.[0] || `Could not auto-match answers from "${ansFile.name}". You can paste Answer Key text or click A/B/C/D below.`
        );
      }
    } catch (err) {
      showCalmNotice('error', err.message || 'Could not parse Answer Key PDF.');
    } finally {
      setParsingAnswerPdf(false);
    }
  };

  const handleParseAnswerText = async () => {
    if (!rawAnswerPasteText.trim()) return;
    if (questions.length === 0) {
      showCalmNotice('warning', 'Please upload your Questions PDF (or paste questions) in Step 1A first.');
      return;
    }
    setParsingAnswerPdf(true);
    setNotice(null);
    try {
      const res = await parseLiveQuizAnswerPdf(null, {
        questions,
        rawText: rawAnswerPasteText,
      });
      const updated = Array.isArray(res?.questions) ? res.questions : questions;
      const matchedCnt = res?.matchedAnswerCount ?? 0;
      const missingCnt = res?.missingAnswerCount ?? updated.filter((q) => !q.correctOptionId).length;
      setQuestions(updated);
      setAnswerFileName('Pasted Answer Key');
      setParseReport((prev) => ({
        ...(prev || { fileName: sourceFileName || 'Questions', pageCount: 1 }),
        answerFileName: 'Pasted Answer Key',
        answerPageCount: 1,
        questionCount: updated.length,
        matchedAnswerCount: matchedCnt,
        missingCount: missingCnt,
        warnings: res?.warnings || [],
      }));
      if (matchedCnt > 0) {
        showCalmNotice('success', `Matched ${matchedCnt}/${updated.length} Answer Keys & Solutions!`);
      } else {
        showCalmNotice('warning', res?.warnings?.[0] || 'Could not match numbered answers from pasted text.');
      }
    } catch (err) {
      showCalmNotice('error', err.message || 'Could not parse Answer Key text.');
    } finally {
      setParsingAnswerPdf(false);
    }
  };

  const handleParseText = async () => {
    if (!rawPasteText.trim()) return;
    setParsingPdf(true);
    setNotice(null);
    try {
      const res = await parseLiveQuizPdf(null, { defaultMarks, rawText: rawPasteText });
      const extracted = Array.isArray(res?.questions) ? res.questions : [];
      setQuestions(extracted);
      if (!title.trim()) {
        setTitle(`Daily MCQ Live Quiz — ${new Date().toLocaleDateString('en-IN')}`);
      }
      setParseReport({
        fileName: 'Pasted MCQ Text',
        pageCount: 1,
        questionCount: extracted.length,
        missingCount: res?.missingAnswerCount ?? 0,
        warnings: res?.warnings || [],
        method: res?.extractionMethod || 'deterministic',
      });
    } catch (err) {
      showCalmNotice('error', err.message || 'Could not parse pasted text.');
    } finally {
      setParsingPdf(false);
    }
  };

  const updateQuestionField = (idx, field, val) => {
    setQuestions((prev) =>
      prev.map((q, i) => (i === idx ? { ...q, [field]: val } : q))
    );
  };

  const updateOptionText = (qIdx, optId, val) => {
    setQuestions((prev) =>
      prev.map((q, i) => {
        if (i !== qIdx) return q;
        return {
          ...q,
          options: (q.options || []).map((o) => (o.id === optId ? { ...o, text: val } : o)),
        };
      })
    );
  };

  const addManualQuestion = () => {
    setQuestions((prev) => [...prev, makeBlankQuestion(prev.length + 1, defaultMarks)]);
  };

  const removeQuestion = (idx) => {
    setQuestions((prev) =>
      prev
        .filter((_, i) => i !== idx)
        .map((q, newIdx) => ({ ...q, id: `Q${newIdx + 1}` }))
    );
  };

  const applyQuickTimePreset = (preset) => {
    const now = new Date();
    if (preset === 'live_now') {
      // Current minute is already <= Date.now(), so quiz goes LIVE immediately without wasting 60s
      const d = new Date(now.getTime());
      setWindowStart(toLocalDateTimeInput(d));
    } else if (preset === 'lobby_5m') {
      const leadMins = Math.max(1, (Number(lobbyMinutes) || 5) - 1);
      const d = new Date(now.getTime() + leadMins * 60 * 1000);
      setWindowStart(toLocalDateTimeInput(d));
    } else if (preset === 'tonight_8pm') {
      const d = new Date(now);
      d.setHours(20, 0, 0, 0);
      if (d.getTime() < now.getTime()) d.setDate(d.getDate() + 1);
      setWindowStart(toLocalDateTimeInput(d));
    }
  };

  const handleSaveQuiz = async (targetStatus) => {
    if (!title.trim()) {
      showCalmNotice('error', 'Please enter a title for the Daily Live Quiz.');
      return;
    }
    if (questions.length === 0) {
      showCalmNotice('error', 'Upload a Daily MCQ PDF or add at least one question.');
      return;
    }
    if (targetStatus === 'published' && missingKeyCount > 0) {
      showCalmNotice(
        'error',
        `${missingKeyCount} question(s) still need a Correct Answer (A/B/C/D) selected before publishing.`
      );
      return;
    }

    setSavingQuiz(true);
    setNotice(null);
    try {
      const startIsoWithOffset = windowStart.length === 16 ? `${windowStart}:00+05:30` : windowStart;
      const qSec = Math.max(0, Number(questionTimeSeconds) || 0);
      const totalQSec =
        qSec > 0 || questions.some((q) => Number(q.timeSeconds) > 0)
          ? questions.reduce((sum, q) => sum + (Number(q.timeSeconds) || qSec || 60), 0)
          : 0;
      const minNeededDur = totalQSec > 0 ? Math.max(1, Math.ceil(totalQSec / 60)) : 1;
      const effDuration =
        totalQSec > 0 && !durationManuallySet
          ? minNeededDur
          : Math.max(Number(durationMinutes) || 30, minNeededDur);
      const effLobby = Math.max(0, Math.min(120, Number(lobbyMinutes ?? 5) || 0));
      const payload = {
        title: title.trim(),
        group,
        subject,
        windowStart: startIsoWithOffset,
        durationMinutes: effDuration,
        questionTimeSeconds: qSec,
        lobbyMinutes: effLobby,
        answerReleaseMode,
        maxParticipants: Number(maxParticipants) || 300,
        visibility,
        sourceFileName,
        questions: questions.map((q, idx) => ({
          id: `Q${idx + 1}`,
          caseTitle: String(q.caseTitle || '').trim(),
          caseStudy: String(q.caseStudy || '').trim(),
          prompt: String(q.prompt || '').trim(),
          options: (q.options || []).map((o) => ({
            id: o.id,
            text: String(o.text || '').trim(),
          })),
          correctOptionId: String(q.correctOptionId || '').trim().toUpperCase(),
          explanation: String(q.explanation || '').trim(),
          marks: Number(q.marks) || 1,
          ...(Number(q.timeSeconds) > 0 ? { timeSeconds: Number(q.timeSeconds) } : {}),
        })),
      };

      if (editingQuizId) {
        await patchMentorLiveQuiz(editingQuizId, payload);
        if (targetStatus === 'published') {
          await publishMentorLiveQuiz(editingQuizId, { publish: true, sendNotification: false });
        }
        showCalmNotice('success', `Updated "${payload.title}".`);
      } else {
        await createMentorLiveQuiz({ ...payload, status: targetStatus });
        showCalmNotice(
          'success',
          targetStatus === 'published'
            ? `Published "${payload.title}" (${group}, max ${payload.maxParticipants} concurrent students).`
            : `Saved draft "${payload.title}".`
        );
      }
      resetComposer();
      setActiveTab('quizzes');
      await loadQuizzes();
    } catch (err) {
      showCalmNotice('error', err.message || 'Could not save quiz.');
    } finally {
      setSavingQuiz(false);
    }
  };

  const handleEditQuiz = async (quizId) => {
    setBusyAction(`edit-${quizId}`);
    try {
      const res = await getMentorLiveQuiz(quizId);
      const q = res?.quiz;
      if (!q) return;
      setEditingQuizId(q.quizId);
      setTitle(q.title || '');
      setGroup(GROUPS.includes(q.group) ? q.group : 'Group 1');
      setSubject(q.subject || 'Mixed / Daily MCQ');
      if (q.windowStart) {
        setWindowStart(toLocalDateTimeInput(new Date(q.windowStart)));
      }
      setDurationMinutes(q.durationMinutes || 30);
      setDurationManuallySet(true);
      setQuestionTimeSeconds(Number(q.questionTimeSeconds) || 0);
      setLobbyMinutes(q.lobbyMinutes != null ? Number(q.lobbyMinutes) : 5);
      setAnswerReleaseMode(q.answerReleaseMode || 'on_quiz_end');
      setMaxParticipants(q.maxParticipants || 300);
      setVisibility(q.visibility || 'follow_global');
      setSourceFileName(q.sourceFileName || '');
      setQuestions(Array.isArray(q.questions) ? q.questions : []);
      setOpenCaseMap({});
      setParseReport(null);
      setActiveTab('composer');
    } catch (err) {
      showCalmNotice('error', err.message || 'Could not open quiz for editing.');
    } finally {
      setBusyAction('');
    }
  };

  const handleToggleRollout = async (nextMode) => {
    const confirmMsg =
      nextMode === 'all'
        ? 'Open Daily Live Quiz to ALL eligible students on Android APK & Student Webapp (up to 300 concurrent seats per quiz)?'
        : 'Switch back to UMP0000 Live Test Mode? Real students will safely see "Coming Soon" while UMP0000 stays live.';
    if (!window.confirm(confirmMsg)) return;
    setBusyAction('rollout');
    try {
      const res = await updateLiveQuizSettings({ rolloutMode: nextMode });
      if (res?.settings) setSettings(res.settings);
      showCalmNotice(
        'success',
        nextMode === 'all'
          ? 'Daily Live Quiz is now LIVE for all group-targeted students.'
          : 'Switched to UMP0000 Live Test Mode — only UMP0000 sees live quizzes.'
      );
    } catch (err) {
      showCalmNotice('error', err.message || 'Failed to update rollout mode.');
    } finally {
      setBusyAction('');
    }
  };

  const handleResetUmp0000 = async (quizId) => {
    setBusyAction(`reset-${quizId}`);
    try {
      await resetTestStudentAttempt(quizId, 'UMP0000');
      showCalmNotice('success', 'Reset UMP0000 test attempt — ready for a fresh test run on APK or Webapp.');
      await loadQuizzes();
      if (selectedResultsQuizId === quizId) {
        await openResults(quizId);
      }
    } catch (err) {
      showCalmNotice('error', err.message || 'Could not reset UMP0000 attempt.');
    } finally {
      setBusyAction('');
    }
  };

  const handlePublishToggle = async (quiz) => {
    const nextPub = quiz.status !== 'published';
    setBusyAction(`pub-${quiz.quizId}`);
    try {
      await publishMentorLiveQuiz(quiz.quizId, { publish: nextPub, sendNotification: false });
      showCalmNotice('success', nextPub ? `Published "${quiz.title}".` : `Moved "${quiz.title}" to drafts.`);
      await loadQuizzes();
    } catch (err) {
      showCalmNotice('error', err.message || 'Could not change quiz status.');
    } finally {
      setBusyAction('');
    }
  };

  const handleDeleteQuiz = async (quiz) => {
    if (!window.confirm(`Delete "${quiz.title}" and all attempts? This cannot be undone.`)) return;
    setBusyAction(`del-${quiz.quizId}`);
    try {
      await deleteMentorLiveQuiz(quiz.quizId);
      if (selectedResultsQuizId === quiz.quizId) {
        setSelectedResultsQuizId(null);
        setResultsData(null);
      }
      showCalmNotice('success', `Deleted "${quiz.title}".`);
      await loadQuizzes();
    } catch (err) {
      showCalmNotice('error', err.message || 'Could not delete quiz.');
    } finally {
      setBusyAction('');
    }
  };

  const openResults = async (quizId) => {
    setSelectedResultsQuizId(quizId);
    setResultsLoading(true);
    try {
      const data = await getMentorLiveQuizResults(quizId);
      setResultsData(data);
    } catch (err) {
      showCalmNotice('error', err.message || 'Could not load quiz leaderboard.');
    } finally {
      setResultsLoading(false);
    }
  };

  const isUmp0000Only = settings?.rolloutMode !== 'all';

  return (
    <div className="space-y-6 max-w-6xl mx-auto" data-testid="live-quiz-studio">
      {/* Rollout Gate & Capacity Control Card */}
      <div className="bg-white border border-slate-200 rounded-xl p-5 shadow-sm">
        <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-4">
          <div className="flex items-start gap-3.5">
            <div
              className={`w-10 h-10 rounded-lg flex items-center justify-center shrink-0 ${
                isUmp0000Only
                  ? 'bg-blue-50 text-blue-700 border border-blue-200'
                  : 'bg-emerald-50 text-emerald-700 border border-emerald-200'
              }`}
            >
              <ShieldCheck className="w-5 h-5" />
            </div>
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-base font-bold text-slate-900">
                  {isUmp0000Only ? 'UMP0000 Live Test Gate Active' : 'Live for All Group-Targeted Students'}
                </h2>
                <span
                  className={`text-xs font-semibold px-2.5 py-0.5 rounded-full border ${
                    isUmp0000Only
                      ? 'bg-amber-50 text-amber-700 border-amber-200'
                      : 'bg-emerald-50 text-emerald-700 border-emerald-200'
                  }`}
                >
                  {isUmp0000Only ? 'UMP0000 ONLY' : 'ALL STUDENTS'}
                </span>
                <span className="text-xs font-semibold px-2.5 py-0.5 rounded-full bg-blue-50 text-blue-700 border border-blue-200">
                  Up to {settings?.defaultMaxParticipants || 300} Concurrent Seats
                </span>
              </div>
              <p className="text-sm text-slate-600 mt-1">
                {isUmp0000Only
                  ? 'Published quizzes appear live on Android APK & Student Webapp ONLY for UMP0000 so you can verify everything end-to-end. All other students safely see "Coming Soon".'
                  : 'Group 1, Group 2, and Both Groups students automatically receive their scheduled Daily Live Quizzes with ICAI scoring & anti-leak solution unlock.'}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2.5 shrink-0">
            {isUmp0000Only ? (
              <button
                type="button"
                disabled={busyAction === 'rollout'}
                onClick={() => handleToggleRollout('all')}
                data-testid="open-rollout-all-btn"
                className="px-4 py-2 rounded-lg text-sm font-semibold bg-blue-700 hover:bg-blue-800 text-white transition-colors disabled:opacity-50"
              >
                Open to All Students
              </button>
            ) : (
              <button
                type="button"
                disabled={busyAction === 'rollout'}
                onClick={() => handleToggleRollout('ump0000_only')}
                data-testid="restrict-rollout-ump0000-btn"
                className="px-4 py-2 rounded-lg text-sm font-semibold bg-slate-100 hover:bg-slate-200 text-slate-800 border border-slate-300 transition-colors disabled:opacity-50"
              >
                Restrict to UMP0000 Only
              </button>
            )}
          </div>
        </div>
      </div>

      {/* Calm Notification Banner */}
      {notice && (
        <div
          className={`rounded-xl border px-4 py-3 flex items-center justify-between gap-3 text-sm ${
            notice.type === 'error'
              ? 'bg-rose-50 border-rose-200 text-rose-800'
              : notice.type === 'warning'
              ? 'bg-amber-50 border-amber-200 text-amber-800'
              : 'bg-blue-50 border-blue-200 text-blue-900'
          }`}
        >
          <div className="flex items-center gap-2.5">
            {notice.type === 'error' || notice.type === 'warning' ? (
              <AlertTriangle className="w-4 h-4 shrink-0" />
            ) : (
              <CheckCircle2 className="w-4 h-4 shrink-0 text-blue-700" />
            )}
            <span>{notice.message}</span>
          </div>
          <button
            type="button"
            onClick={() => setNotice(null)}
            className="text-xs font-semibold opacity-75 hover:opacity-100"
          >
            Dismiss
          </button>
        </div>
      )}

      {/* Navigation Tabs */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 pb-3">
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setActiveTab('quizzes')}
            className={`px-4 py-2 rounded-lg text-sm font-semibold transition-colors ${
              activeTab === 'quizzes'
                ? 'bg-blue-700 text-white'
                : 'bg-white text-slate-700 border border-slate-200 hover:bg-slate-50'
            }`}
          >
            Scheduled & Live Quizzes ({quizzes.length})
          </button>
          <button
            type="button"
            onClick={() => {
              if (activeTab !== 'composer' && !editingQuizId) resetComposer();
              setActiveTab('composer');
            }}
            data-testid="new-live-quiz-tab"
            className={`inline-flex items-center gap-1.5 px-4 py-2 rounded-lg text-sm font-semibold transition-colors ${
              activeTab === 'composer'
                ? 'bg-blue-700 text-white'
                : 'bg-blue-50 text-blue-700 border border-blue-200 hover:bg-blue-100'
            }`}
          >
            <Plus className="w-4 h-4" />
            {editingQuizId ? 'Editing Quiz' : 'Upload Daily MCQ PDF'}
          </button>
        </div>

        <button
          type="button"
          onClick={loadQuizzes}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-white border border-slate-200 text-slate-700 hover:bg-slate-50"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
          Refresh
        </button>
      </div>

      {/* TAB 1: SCHEDULED & PAST QUIZZES */}
      {activeTab === 'quizzes' && (
        <div className="space-y-4">
          {loading ? (
            <div className="bg-white border border-slate-200 rounded-xl p-10 text-center text-sm text-slate-500">
              Loading Daily Live Quizzes…
            </div>
          ) : quizzes.length === 0 ? (
            <div className="bg-white border border-slate-200 rounded-xl p-10 text-center space-y-3">
              <div className="w-12 h-12 rounded-xl bg-blue-50 text-blue-700 flex items-center justify-center mx-auto">
                <Zap className="w-6 h-6" />
              </div>
              <h3 className="text-base font-bold text-slate-900">No Daily Live Quizzes Scheduled Yet</h3>
              <p className="text-sm text-slate-600 max-w-md mx-auto">
                Upload a Daily MCQ PDF (with Questions + Answer Key) to auto-extract MCQs, schedule for Group 1, Group 2, or Both Groups, and test live on UMP0000.
              </p>
              <button
                type="button"
                onClick={() => {
                  resetComposer();
                  setActiveTab('composer');
                }}
                className="inline-flex items-center gap-2 px-4 py-2.5 rounded-lg text-sm font-semibold bg-blue-700 hover:bg-blue-800 text-white"
              >
                <Upload className="w-4 h-4" />
                Upload Daily MCQ PDF
              </button>
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-4">
              {quizzes.map((q) => {
                const pStyle = PHASE_STYLES[q.phase] || PHASE_STYLES.upcoming;
                return (
                  <div
                    key={q.quizId}
                    className="bg-white border border-slate-200 rounded-xl p-5 shadow-sm flex flex-col lg:flex-row lg:items-center lg:justify-between gap-4"
                  >
                    <div className="space-y-1.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className={`text-[11px] font-bold px-2.5 py-0.5 rounded-full border ${pStyle.cls}`}>
                          {pStyle.label}
                        </span>
                        <span className="text-xs font-semibold px-2.5 py-0.5 rounded-full bg-blue-50 text-blue-700 border border-blue-200">
                          {q.group}
                        </span>
                        <span className="text-xs font-medium text-slate-500">{q.subject}</span>
                        {q.ump0000Attempted && (
                          <span className="text-[11px] font-semibold px-2 py-0.5 rounded bg-slate-100 text-slate-700">
                            UMP0000 Tested
                          </span>
                        )}
                      </div>
                      <h3 className="text-base font-bold text-slate-900">{q.title}</h3>
                      <div className="flex flex-wrap items-center gap-4 text-xs text-slate-600">
                        <span className="inline-flex items-center gap-1">
                          <Clock className="w-3.5 h-3.5 text-slate-400" />
                          {formatWindowRange(q.windowStart, q.windowEnd)} ({q.durationMinutes} min
                          {q.questionTimeSeconds > 0 ? ` · ${q.questionTimeSeconds}s/Q` : ''}
                          {q.lobbyMinutes != null
                            ? q.lobbyMinutes > 0
                              ? ` · ${q.lobbyMinutes}m Lobby`
                              : ' · Direct Start'
                            : ' · 5m Lobby'}
                          )
                        </span>
                        <span className="inline-flex items-center gap-1">
                          <FileText className="w-3.5 h-3.5 text-slate-400" />
                          {q.questionCount} Qs · {q.totalMarks} Marks (No Negative)
                        </span>
                        <span className="inline-flex items-center gap-1">
                          <Users className="w-3.5 h-3.5 text-slate-400" />
                          {q.joinedCount || 0} / {q.maxParticipants || 300} Students ({q.submittedCount || 0} submitted)
                        </span>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-2 shrink-0">
                      <button
                        type="button"
                        onClick={() => openResults(q.quizId)}
                        className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg text-xs font-semibold bg-blue-50 hover:bg-blue-100 text-blue-800 border border-blue-200"
                      >
                        <Trophy className="w-3.5 h-3.5" />
                        Leaderboard & Stats
                      </button>

                      <button
                        type="button"
                        disabled={busyAction === `reset-${q.quizId}`}
                        onClick={() => handleResetUmp0000(q.quizId)}
                        title="Clear UMP0000's attempt so you can test this quiz again on APK or Webapp"
                        className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg text-xs font-semibold bg-white hover:bg-slate-50 text-slate-700 border border-slate-200"
                      >
                        <RotateCcw className="w-3.5 h-3.5" />
                        Reset UMP0000
                      </button>

                      <button
                        type="button"
                        disabled={busyAction === `edit-${q.quizId}`}
                        onClick={() => handleEditQuiz(q.quizId)}
                        className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg text-xs font-semibold bg-white hover:bg-slate-50 text-slate-700 border border-slate-200"
                      >
                        <Pencil className="w-3.5 h-3.5" />
                        Edit
                      </button>

                      <button
                        type="button"
                        disabled={busyAction === `pub-${q.quizId}`}
                        onClick={() => handlePublishToggle(q)}
                        className={`inline-flex items-center gap-1.5 px-3 py-2 rounded-lg text-xs font-semibold border ${
                          q.status === 'published'
                            ? 'bg-amber-50 hover:bg-amber-100 text-amber-800 border-amber-200'
                            : 'bg-blue-700 hover:bg-blue-800 text-white border-blue-700'
                        }`}
                      >
                        {q.status === 'published' ? 'Unpublish' : 'Publish'}
                      </button>

                      <button
                        type="button"
                        disabled={busyAction === `del-${q.quizId}`}
                        onClick={() => handleDeleteQuiz(q)}
                        className="p-2 rounded-lg text-rose-600 hover:bg-rose-50 border border-slate-200"
                        title="Delete quiz"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {/* Live Leaderboard & Per-Question Accuracy Panel */}
          {selectedResultsQuizId && (
            <div className="bg-white border border-blue-200 rounded-xl p-5 shadow-sm space-y-5">
              <div className="flex items-center justify-between border-b border-slate-200 pb-3">
                <div>
                  <h3 className="text-base font-bold text-slate-900">
                    Live Room & Podium — {resultsData?.quiz?.title || selectedResultsQuizId}
                  </h3>
                  {resultsData?.summary && (
                    <p className="text-xs text-slate-600 mt-0.5">
                      Real Students Joined: {resultsData.summary.joinedCount} / {resultsData.summary.maxParticipants} ·
                      Submitted: {resultsData.summary.submittedCount} · Test Accounts: {resultsData.summary.testStudentCount}
                    </p>
                  )}
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => openResults(selectedResultsQuizId)}
                    className="px-3 py-1.5 rounded-lg text-xs font-semibold bg-blue-50 text-blue-700 border border-blue-200"
                  >
                    Refresh Live
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setSelectedResultsQuizId(null);
                      setResultsData(null);
                    }}
                    className="px-3 py-1.5 rounded-lg text-xs font-semibold bg-slate-100 text-slate-700"
                  >
                    Close
                  </button>
                </div>
              </div>

              {resultsLoading ? (
                <p className="text-sm text-slate-500 py-6 text-center">Loading live leaderboard…</p>
              ) : (
                <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
                  {/* Ranked Participants */}
                  <div>
                    <h4 className="text-xs font-bold uppercase tracking-wider text-slate-500 mb-2.5">
                      Leaderboard (Score ↓ · Fastest Time ↑)
                    </h4>
                    {(resultsData?.rows || []).length === 0 ? (
                      <p className="text-sm text-slate-500 bg-slate-50 rounded-lg p-4">
                        No students have joined this room yet.
                      </p>
                    ) : (
                      <div className="border border-slate-200 rounded-lg overflow-hidden">
                        <table className="w-full text-left text-xs">
                          <thead className="bg-slate-50 text-slate-600 border-b border-slate-200">
                            <tr>
                              <th className="py-2.5 px-3 font-semibold">Rank</th>
                              <th className="py-2.5 px-3 font-semibold">Student</th>
                              <th className="py-2.5 px-3 font-semibold">Score</th>
                              <th className="py-2.5 px-3 font-semibold">Time</th>
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-slate-100">
                            {resultsData.rows.map((r) => (
                              <tr key={r.studentId} className="hover:bg-slate-50">
                                <td className="py-2.5 px-3 font-bold text-slate-800">
                                  {r.rank ? `#${r.rank}` : 'In Lobby'}
                                </td>
                                <td className="py-2.5 px-3">
                                  <div className="font-semibold text-slate-900 flex items-center gap-1.5">
                                    <span>{r.name}</span>
                                    {r.isTestStudent && (
                                      <span className="text-[10px] px-1.5 py-0.5 rounded bg-amber-100 text-amber-800 font-bold">
                                        TEST
                                      </span>
                                    )}
                                  </div>
                                  <div className="text-[11px] text-slate-500">
                                    {r.studentId} · {r.group}
                                  </div>
                                </td>
                                <td className="py-2.5 px-3 font-bold text-blue-700">
                                  {r.status === 'submitted' ? `${r.score}/${r.total} (${r.accuracy}%)` : 'Attempting…'}
                                </td>
                                <td className="py-2.5 px-3 text-slate-600">
                                  {r.status === 'submitted' ? formatDurationSec(r.timeSeconds) : '—'}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </div>

                  {/* Per-Question Accuracy */}
                  <div>
                    <h4 className="text-xs font-bold uppercase tracking-wider text-slate-500 mb-2.5">
                      Question-Wise Accuracy
                    </h4>
                    <div className="space-y-2 max-h-80 overflow-y-auto pr-1">
                      {(resultsData?.questionStats || []).map((qs) => (
                        <div key={qs.id} className="border border-slate-200 rounded-lg p-3 bg-slate-50/50">
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-xs font-bold text-slate-800">
                              Q{qs.number} · Key: {qs.correctOptionId}
                            </span>
                            <span className="text-xs font-semibold text-blue-700">
                              {qs.accuracyPct}% Correct ({qs.correctCount} right, {qs.skippedCount} skipped)
                            </span>
                          </div>
                          <p className="text-xs text-slate-600 mt-1 line-clamp-2">{qs.prompt}</p>
                        </div>
                      ))}
                    </div>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* TAB 2: UPLOAD DAILY MCQ PDF & REVIEW COMPOSER */}
      {activeTab === 'composer' && (
        <div className="space-y-6">
          {/* Step 1: Upload Questions PDF + Separate Answer Key / Solutions PDF */}
          <div className="bg-white border border-slate-200 rounded-xl p-5 shadow-sm space-y-4">
            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
              <div>
                <h3 className="text-base font-bold text-slate-900">
                  1. Upload Questions PDF & Separate Answer Key / Solutions PDF
                </h3>
                <p className="text-xs text-slate-600 mt-0.5">
                  Upload your <strong>MCQ Questions PDF</strong> in Step 1A and your separate{' '}
                  <strong>Answer Key / Solutions PDF</strong> in Step 1B — we automatically match every question with its correct option (A/B/C/D) &amp; explanation, including <strong>mixed multi-chapter PDFs</strong> where numbering restarts per chapter!
                </p>
              </div>
              <div className="flex items-center gap-2 shrink-0">
                <label className="text-xs font-semibold text-slate-600">Default Marks / Q:</label>
                <select
                  value={defaultMarks}
                  onChange={(e) => setDefaultMarks(Number(e.target.value) || 1)}
                  className="border border-slate-300 rounded-lg px-2.5 py-1.5 text-xs font-semibold bg-white"
                >
                  <option value={1}>+1 Mark (0 Neg)</option>
                  <option value={2}>+2 Marks (0 Neg)</option>
                </select>
              </div>
            </div>

            {/* Two Side-by-Side Upload Cards: 1A Questions PDF + 1B Answer Key / Solutions PDF */}
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {/* 1A: Questions PDF */}
              <div className="border border-blue-200 bg-blue-50/40 rounded-xl p-4 space-y-3">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <span className="inline-block text-[11px] font-bold uppercase tracking-wider text-blue-700 bg-blue-100 px-2 py-0.5 rounded">
                      Step 1A · Questions PDF
                    </span>
                    <h4 className="text-sm font-bold text-slate-900 mt-1">
                      MCQ Paper or Topic-Wise Questions PDF
                    </h4>
                    <p className="text-xs text-slate-600 mt-0.5">
                      Supports standard & coaching MCQs (1., Q1, M-1, Case Scenarios) plus Topic-Wise Solved Question PDFs.
                    </p>
                  </div>
                  {sourceFileName && (
                    <span className="text-[11px] font-semibold px-2 py-1 rounded bg-white border border-blue-200 text-blue-800 max-w-[160px] truncate">
                      {sourceFileName}
                    </span>
                  )}
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <label
                    data-testid="upload-daily-mcq-pdf-label"
                    className={`inline-flex items-center gap-2 px-4 py-2.5 rounded-lg text-xs sm:text-sm font-semibold cursor-pointer transition-colors ${
                      parsingPdf
                        ? 'bg-slate-200 text-slate-600 cursor-wait'
                        : 'bg-blue-700 hover:bg-blue-800 text-white'
                    }`}
                  >
                    <Upload className="w-4 h-4" />
                    {parsingPdf
                      ? 'Extracting Questions…'
                      : sourceFileName
                      ? 'Replace Questions PDF'
                      : 'Upload Questions PDF'}
                    <input
                      type="file"
                      accept="application/pdf,.pdf"
                      disabled={parsingPdf || parsingAnswerPdf}
                      onChange={handlePdfUpload}
                      className="hidden"
                    />
                  </label>

                  <button
                    type="button"
                    onClick={() => setShowPasteBox((v) => !v)}
                    className="px-3 py-2 rounded-lg text-xs font-semibold bg-white border border-slate-200 text-slate-700 hover:bg-slate-50"
                  >
                    {showPasteBox ? 'Hide Paste Box' : 'Or Paste Questions'}
                  </button>
                </div>

                {showPasteBox && (
                  <div className="space-y-2 pt-1">
                    <textarea
                      rows={4}
                      value={rawPasteText}
                      onChange={(e) => setRawPasteText(e.target.value)}
                      placeholder="Paste numbered MCQs (1. ... (A) ... (B) ... (C) ... (D) ...)"
                      className="w-full border border-slate-300 rounded-lg p-2.5 text-xs font-mono bg-white"
                    />
                    <button
                      type="button"
                      disabled={parsingPdf || !rawPasteText.trim()}
                      onClick={handleParseText}
                      className="px-3.5 py-1.5 rounded-lg text-xs font-semibold bg-blue-700 text-white disabled:opacity-50"
                    >
                      Extract Pasted Questions
                    </button>
                  </div>
                )}
              </div>

              {/* 1B: Separate Answer Key / Solutions PDF */}
              <div className="border border-blue-200 bg-slate-50 rounded-xl p-4 space-y-3">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <span className="inline-block text-[11px] font-bold uppercase tracking-wider text-blue-700 bg-blue-100 px-2 py-0.5 rounded">
                      Step 1B · Answer Key / Solutions PDF
                    </span>
                    <h4 className="text-sm font-bold text-slate-900 mt-1">
                      Separate Answers & Explanations PDF
                    </h4>
                    <p className="text-xs text-slate-600 mt-0.5">
                      Auto-matches correct options (A/B/C/D) & solutions to Q1…QN.
                    </p>
                  </div>
                  {answerFileName && (
                    <span className="text-[11px] font-semibold px-2 py-1 rounded bg-white border border-emerald-200 text-emerald-800 max-w-[160px] truncate">
                      {answerFileName}
                    </span>
                  )}
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <label
                    data-testid="upload-answer-key-pdf-label"
                    className={`inline-flex items-center gap-2 px-4 py-2.5 rounded-lg text-xs sm:text-sm font-semibold cursor-pointer transition-colors ${
                      parsingAnswerPdf
                        ? 'bg-slate-200 text-slate-600 cursor-wait'
                        : 'bg-blue-700 hover:bg-blue-800 text-white'
                    }`}
                  >
                    <CheckCircle2 className="w-4 h-4" />
                    {parsingAnswerPdf
                      ? 'Matching Answer Keys…'
                      : answerFileName
                      ? 'Replace Answer PDF'
                      : 'Upload Answer / Solutions PDF'}
                    <input
                      type="file"
                      accept="application/pdf,.pdf"
                      disabled={parsingPdf || parsingAnswerPdf}
                      onChange={handleAnswerPdfUpload}
                      className="hidden"
                    />
                  </label>

                  <button
                    type="button"
                    onClick={() => setShowAnswerPasteBox((v) => !v)}
                    className="px-3 py-2 rounded-lg text-xs font-semibold bg-white border border-slate-200 text-slate-700 hover:bg-slate-50"
                  >
                    {showAnswerPasteBox ? 'Hide Answer Box' : 'Or Paste Answers'}
                  </button>
                </div>

                {showAnswerPasteBox && (
                  <div className="space-y-2 pt-1">
                    <textarea
                      rows={4}
                      value={rawAnswerPasteText}
                      onChange={(e) => setRawAnswerPasteText(e.target.value)}
                      placeholder="Paste Answer Key / Solutions (e.g. 1. (B) - Explanation..., 2. (C) ...)"
                      className="w-full border border-slate-300 rounded-lg p-2.5 text-xs font-mono bg-white"
                    />
                    <button
                      type="button"
                      disabled={parsingAnswerPdf || !rawAnswerPasteText.trim()}
                      onClick={handleParseAnswerText}
                      className="px-3.5 py-1.5 rounded-lg text-xs font-semibold bg-blue-700 text-white disabled:opacity-50"
                    >
                      Match Pasted Answers
                    </button>
                  </div>
                )}
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
              <button
                type="button"
                onClick={addManualQuestion}
                className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-semibold bg-blue-50 border border-blue-200 text-blue-700 hover:bg-blue-100"
              >
                <Plus className="w-3.5 h-3.5" />
                Add Question Manually
              </button>

              {pendingAnswerFile && questions.length === 0 && (
                <span className="text-xs font-semibold text-blue-700">
                  Answer Key PDF "{pendingAnswerFile.name}" queued — upload Questions PDF in Step 1A to match!
                </span>
              )}
            </div>

            {parseReport && (
              <div className="bg-slate-50 border border-slate-200 rounded-lg p-3.5 text-xs text-slate-700 flex flex-wrap items-center justify-between gap-2">
                <div>
                  <span className="font-bold text-slate-900">{parseReport.fileName}</span> ({parseReport.pageCount} page
                  {parseReport.pageCount === 1 ? '' : 's'})
                  {parseReport.answerFileName ? (
                    <>
                      {' '}
                      + <span className="font-bold text-slate-900">{parseReport.answerFileName}</span>
                    </>
                  ) : null}{' '}
                  · Extracted <span className="font-bold text-blue-700">{parseReport.questionCount} MCQs</span>
                  {missingKeyCount > 0 ? (
                    <span className="text-amber-700 font-semibold">
                      {' '}
                      · {missingKeyCount} question(s) waiting for Answer Key (upload Answer PDF in Step 1B or click A/B/C/D below)
                    </span>
                  ) : (
                    <span className="text-emerald-700 font-semibold">
                      {' '}
                      · All answer keys matched ({questions.length}/{questions.length})
                    </span>
                  )}
                </div>
              </div>
            )}
          </div>

          {/* Step 2: Cohort (Group-Wise Only) & Live Window */}
          <div className="bg-white border border-slate-200 rounded-xl p-5 shadow-sm space-y-4">
            <h3 className="text-base font-bold text-slate-900">2. Cohort & Live Quiz Schedule</h3>

            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
              <div className="md:col-span-2">
                <label className="block text-xs font-semibold text-slate-700 mb-1">Quiz Title</label>
                <input
                  type="text"
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  placeholder="e.g. Daily Live Quiz — Audit SA 200 & SA 240"
                  className="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm"
                />
              </div>

              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">Subject Label</label>
                <select
                  value={subject}
                  onChange={(e) => setSubject(e.target.value)}
                  className="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm bg-white"
                >
                  {SUBJECTS.map((s) => (
                    <option key={s} value={s}>
                      {s}
                    </option>
                  ))}
                </select>
              </div>

              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">
                  Target Group (Group-Wise Cohort)
                </label>
                <div className="grid grid-cols-3 gap-1.5">
                  {GROUPS.map((g) => (
                    <button
                      key={g}
                      type="button"
                      onClick={() => setGroup(g)}
                      className={`py-2 px-2 rounded-lg text-xs font-semibold border transition-colors ${
                        group === g
                          ? 'bg-blue-700 text-white border-blue-700'
                          : 'bg-white text-slate-700 border-slate-300 hover:bg-slate-50'
                      }`}
                    >
                      {g}
                    </button>
                  ))}
                </div>
              </div>

              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">
                  Window Start (IST)
                </label>
                <input
                  type="datetime-local"
                  value={windowStart}
                  onChange={(e) => setWindowStart(e.target.value)}
                  className="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm"
                />
                <div className="flex flex-wrap gap-1.5 mt-1.5">
                  <button
                    type="button"
                    onClick={() => applyQuickTimePreset('live_now')}
                    className="text-[11px] font-semibold px-2 py-0.5 rounded bg-blue-50 text-blue-700 hover:bg-blue-100"
                  >
                    Start Now (Instant Test)
                  </button>
                  <button
                    type="button"
                    onClick={() => applyQuickTimePreset('lobby_5m')}
                    className="text-[11px] font-semibold px-2 py-0.5 rounded bg-slate-100 text-slate-700 hover:bg-slate-200"
                  >
                    +4 Min (Test Lobby)
                  </button>
                  <button
                    type="button"
                    onClick={() => applyQuickTimePreset('tonight_8pm')}
                    className="text-[11px] font-semibold px-2 py-0.5 rounded bg-slate-100 text-slate-700 hover:bg-slate-200"
                  >
                    8:00 PM
                  </button>
                </div>
              </div>

              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">
                  Duration &amp; Room Limit
                </label>
                <div className="flex items-center gap-2">
                  <select
                    data-testid="duration-minutes-select"
                    value={durationMinutes}
                    onChange={(e) => {
                      setDurationMinutes(Number(e.target.value) || 30);
                      setDurationManuallySet(true);
                    }}
                    className="flex-1 border border-slate-300 rounded-lg px-2.5 py-2 text-sm bg-white"
                  >
                    {pacedDurationMinutes > 0 && !DURATION_PRESETS.includes(pacedDurationMinutes) ? (
                      <option value={pacedDurationMinutes}>
                        {pacedDurationMinutes} min (Auto-fit: {formatDurationSec(pacedQuestionTotalSec)})
                      </option>
                    ) : null}
                    {!DURATION_PRESETS.includes(durationMinutes) && durationMinutes !== pacedDurationMinutes ? (
                      <option value={durationMinutes}>{durationMinutes} mins</option>
                    ) : null}
                    {DURATION_PRESETS.map((m) => (
                      <option key={m} value={m}>
                        {m} mins{pacedDurationMinutes === m ? ` (Auto-fit)` : ''}
                      </option>
                    ))}
                  </select>
                  <input
                    type="number"
                    min={1}
                    max={500}
                    value={maxParticipants}
                    onChange={(e) => setMaxParticipants(Number(e.target.value) || 300)}
                    title="Max concurrent students allowed"
                    className="w-24 border border-slate-300 rounded-lg px-2.5 py-2 text-sm"
                  />
                </div>
                <p className="text-[11px] text-slate-500 mt-1">
                  ICAI pattern: No negative marking · Fastest time breaks ties · Max {maxParticipants} seats
                </p>
              </div>

              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">
                  Per-Question Timer (Auto-Next &amp; Sync)
                </label>
                <div className="flex items-center gap-2">
                  <select
                    data-testid="question-timer-select"
                    value={QUESTION_TIMER_PRESETS.some((p) => p.value === questionTimeSeconds) ? questionTimeSeconds : 'custom'}
                    onChange={(e) => {
                      setDurationManuallySet(false);
                      if (e.target.value === 'custom') {
                        setQuestionTimeSeconds((prev) => (prev > 0 ? prev : 25));
                      } else {
                        const nextSec = Number(e.target.value) || 0;
                        setQuestionTimeSeconds(nextSec);
                        if (nextSec === 0) setDurationMinutes(30);
                      }
                    }}
                    className="flex-1 border border-slate-300 rounded-lg px-2.5 py-2 text-sm bg-white"
                  >
                    {QUESTION_TIMER_PRESETS.map((p) => (
                      <option key={p.value} value={p.value}>
                        {p.label}
                      </option>
                    ))}
                    <option value="custom">Custom seconds…</option>
                  </select>
                  {questionTimeSeconds > 0 && (
                    <input
                      type="number"
                      min={5}
                      max={1800}
                      value={questionTimeSeconds}
                      onChange={(e) => {
                        setDurationManuallySet(false);
                        setQuestionTimeSeconds(Math.max(0, Math.min(1800, Number(e.target.value) || 0)));
                      }}
                      title="Seconds allowed per question"
                      className="w-20 border border-slate-300 rounded-lg px-2 py-2 text-sm"
                    />
                  )}
                </div>
                <p className="text-[11px] text-slate-500 mt-1">
                  {questionTimeSeconds > 0
                    ? `${questionTimeSeconds}s per MCQ — early selections wait for others until 00:00, then everyone advances together.`
                    : 'Students can move freely across all questions within the overall quiz duration.'}
                </p>
              </div>

              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">
                  Pre-Quiz Lobby Window
                </label>
                <div className="flex items-center gap-2">
                  <select
                    data-testid="lobby-minutes-select"
                    value={LOBBY_MINUTES_PRESETS.some((p) => p.value === lobbyMinutes) ? lobbyMinutes : 'custom'}
                    onChange={(e) => {
                      if (e.target.value === 'custom') {
                        setLobbyMinutes((prev) => (prev >= 0 ? prev : 5));
                      } else {
                        setLobbyMinutes(Math.max(0, Number(e.target.value) || 0));
                      }
                    }}
                    className="flex-1 border border-slate-300 rounded-lg px-2.5 py-2 text-sm bg-white"
                  >
                    {LOBBY_MINUTES_PRESETS.map((p) => (
                      <option key={p.value} value={p.value}>
                        {p.label}
                      </option>
                    ))}
                    <option value="custom">Custom minutes…</option>
                  </select>
                  {!LOBBY_MINUTES_PRESETS.some((p) => p.value === lobbyMinutes) && (
                    <input
                      type="number"
                      min={0}
                      max={120}
                      value={lobbyMinutes}
                      onChange={(e) => setLobbyMinutes(Math.max(0, Math.min(120, Number(e.target.value) || 0)))}
                      title="Minutes before Window Start that Lobby opens"
                      className="w-20 border border-slate-300 rounded-lg px-2 py-2 text-sm"
                    />
                  )}
                </div>
                <p className="text-[11px] text-slate-500 mt-1">
                  {lobbyMinutes > 0
                    ? `Students can join Lobby ${lobbyMinutes} min early & auto-enter Question 1 at 00:00.`
                    : 'Students enter Question 1 directly when Window Start begins.'}
                </p>
              </div>

              <div className="md:col-span-2">
                <label className="block text-xs font-semibold text-slate-700 mb-1">
                  Answer Key &amp; Explanation Release
                </label>
                <select
                  data-testid="answer-release-select"
                  value={answerReleaseMode}
                  onChange={(e) => setAnswerReleaseMode(e.target.value)}
                  className="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm bg-white"
                >
                  {ANSWER_RELEASE_MODES.map((m) => (
                    <option key={m.value} value={m.value}>
                      {m.label}
                    </option>
                  ))}
                </select>
                <p className="text-[11px] text-slate-500 mt-1">
                  {answerReleaseMode === 'instant_on_submit'
                    ? 'Students see full Answer Key & Solutions immediately after submitting.'
                    : pacedQuestionTotalSec > 0 && answerReleaseMode === 'on_quiz_end'
                    ? `Full Answer Key & Solutions unlock right as Q${questions.length || 1} finishes (${formatDurationSec(
                        pacedQuestionTotalSec
                      )}) — zero 30-minute wait!`
                    : 'Full Answer Key & Solutions unlock as soon as the scheduled quiz duration completes.'}
                </p>
              </div>
            </div>

            {/* Live Timing Summary Strip */}
            <div className="rounded-lg bg-blue-50/70 border border-blue-200 px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2 text-xs text-blue-900">
              <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
                <span>
                  <strong>Lobby:</strong>{' '}
                  {lobbyMinutes > 0 ? `Opens ${lobbyMinutes}m before start` : 'Direct start (0m)'}
                </span>
                <span>
                  <strong>Pace:</strong>{' '}
                  {pacedQuestionTotalSec > 0
                    ? `${questionTimeSeconds}s / Q · Total ${formatDurationSec(pacedQuestionTotalSec)} (${questions.length || 0} Qs)`
                    : `${durationMinutes} min full-quiz timer`}
                </span>
                <span>
                  <strong>Answers Unlock:</strong>{' '}
                  {answerReleaseMode === 'instant_on_submit'
                    ? 'Instant on submit'
                    : pacedQuestionTotalSec > 0 && answerReleaseMode === 'on_quiz_end'
                    ? `After ${formatDurationSec(pacedQuestionTotalSec)} (No 30m wait)`
                    : `After ${durationMinutes}m window`}
                </span>
              </div>
            </div>
          </div>

          {/* Step 3: Review & Edit Extracted Questions */}
          <div className="bg-white border border-slate-200 rounded-xl p-5 shadow-sm space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 pb-3">
              <div>
                <h3 className="text-base font-bold text-slate-900">
                  3. Review & Approve Questions ({questions.length} MCQs · {totalMarks} Marks)
                </h3>
                <p className="text-xs text-slate-600">
                  Solutions remain locked on the server until the live quiz window closes.
                </p>
              </div>
              {missingKeyCount > 0 ? (
                <span className="text-xs font-semibold px-3 py-1 rounded-full bg-amber-50 text-amber-800 border border-amber-200">
                  {missingKeyCount} question(s) missing Answer Key
                </span>
              ) : questions.length > 0 ? (
                <span className="text-xs font-semibold px-3 py-1 rounded-full bg-emerald-50 text-emerald-800 border border-emerald-200">
                  All {questions.length} Answer Keys Ready
                </span>
              ) : null}
            </div>

            {/* Quick-Jump Bar if any question is still missing an Answer Key */}
            {missingKeyCount > 0 && (
              <div className="rounded-lg border border-amber-200 bg-amber-50/70 px-3.5 py-2.5 flex flex-wrap items-center gap-2 text-xs">
                <span className="font-semibold text-amber-900">
                  Jump to question(s) needing Answer Key:
                </span>
                {questions.map((q, qIdx) => {
                  const okKey = ['A', 'B', 'C', 'D'].includes(
                    String(q.correctOptionId || '').toUpperCase()
                  );
                  if (okKey) return null;
                  return (
                    <button
                      key={q.id || qIdx}
                      type="button"
                      onClick={() => {
                        const el = document.getElementById(`live-quiz-qcard-${qIdx}`);
                        if (el && typeof el.scrollIntoView === 'function') {
                          el.scrollIntoView({ behavior: 'smooth', block: 'center' });
                        }
                      }}
                      className="px-2.5 py-1 rounded-md font-bold bg-white border border-amber-300 text-amber-900 hover:bg-amber-100"
                    >
                      Q{qIdx + 1}
                    </button>
                  );
                })}
              </div>
            )}

            {questions.length === 0 ? (
              <p className="text-sm text-slate-500 py-8 text-center">
                Upload a Daily MCQ PDF above or click &ldquo;Add Question Manually&rdquo; to begin.
              </p>
            ) : (
              <div className="space-y-4">
                {questions.map((q, qIdx) => {
                  const normalizedAns = String(q.correctOptionId || '').toUpperCase();
                  const hasValidKey = ['A', 'B', 'C', 'D'].includes(normalizedAns);
                  return (
                    <div
                      id={`live-quiz-qcard-${qIdx}`}
                      key={q.id || qIdx}
                      className={`rounded-xl border p-4 space-y-3 ${
                        hasValidKey ? 'border-slate-200 bg-white' : 'border-amber-300 bg-amber-50/30'
                      }`}
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="px-2.5 py-0.5 rounded-md bg-blue-700 text-white text-xs font-bold">
                            Q{qIdx + 1}
                          </span>
                          <span className="text-xs font-semibold text-slate-600">Marks:</span>
                          <input
                            type="number"
                            min={1}
                            max={20}
                            value={q.marks || 1}
                            onChange={(e) => updateQuestionField(qIdx, 'marks', Number(e.target.value) || 1)}
                            className="w-16 border border-slate-300 rounded px-2 py-1 text-xs"
                          />
                          {hasValidKey ? (
                            <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-md bg-emerald-50 border border-emerald-200 text-emerald-800 text-xs font-bold">
                              Answer: Option {normalizedAns}
                            </span>
                          ) : (
                            <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-md bg-amber-100 border border-amber-300 text-amber-900 text-xs font-bold">
                              Select Correct Option (A / B / C / D)
                            </span>
                          )}
                          {q.caseStudy ? (
                            <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-md bg-blue-50 border border-blue-200 text-blue-800 text-xs font-bold">
                              {q.caseTitle || 'Case Study'}
                            </span>
                          ) : null}
                        </div>
                        <div className="flex items-center gap-3">
                          <button
                            type="button"
                            onClick={() =>
                              setOpenCaseMap((prev) => ({
                                ...prev,
                                [qIdx]: !(prev[qIdx] ?? Boolean(q.caseStudy)),
                              }))
                            }
                            className="text-xs font-semibold text-blue-700 hover:underline"
                          >
                            {(openCaseMap[qIdx] ?? Boolean(q.caseStudy))
                              ? 'Hide Case Study'
                              : '+ Case Study / Passage'}
                          </button>
                          {q.caseStudy && qIdx + 1 < questions.length ? (
                            <button
                              type="button"
                              onClick={() => {
                                updateQuestionField(qIdx + 1, 'caseTitle', q.caseTitle || 'Case Scenario');
                                updateQuestionField(qIdx + 1, 'caseStudy', q.caseStudy);
                                setOpenCaseMap((prev) => ({ ...prev, [qIdx + 1]: true }));
                              }}
                              className="text-xs font-semibold text-slate-600 hover:text-blue-700 hover:underline"
                            >
                              Copy Case to Q{qIdx + 2}
                            </button>
                          ) : null}
                          <button
                            type="button"
                            onClick={() => removeQuestion(qIdx)}
                            className="text-xs font-semibold text-rose-600 hover:underline"
                          >
                            Remove
                          </button>
                        </div>
                      </div>

                      <div className="flex flex-col gap-2.5">
                        <textarea
                          rows={2}
                          value={q.prompt}
                          onChange={(e) => updateQuestionField(qIdx, 'prompt', e.target.value)}
                          placeholder="Question stem…"
                          className="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm"
                        />

                        {(openCaseMap[qIdx] ?? Boolean(q.caseStudy)) && (
                          <div className="-order-1 rounded-lg border border-blue-200 bg-blue-50/40 p-3 space-y-2">
                            <div className="flex items-center justify-between gap-2">
                              <input
                                type="text"
                                value={q.caseTitle || ''}
                                onChange={(e) => updateQuestionField(qIdx, 'caseTitle', e.target.value)}
                                placeholder="Case Scenario Title (e.g. Case Scenario 1 — Q1 to Q4)"
                                className="flex-1 border border-blue-200 rounded-md px-2.5 py-1 text-xs font-semibold bg-white text-slate-800"
                              />
                              {q.caseStudy ? (
                                <button
                                  type="button"
                                  onClick={() => {
                                    updateQuestionField(qIdx, 'caseStudy', '');
                                    updateQuestionField(qIdx, 'caseTitle', '');
                                    setOpenCaseMap((prev) => ({ ...prev, [qIdx]: false }));
                                  }}
                                  className="text-[11px] font-semibold text-rose-600 hover:underline"
                                >
                                  Clear Case
                                </button>
                              ) : null}
                            </div>
                            <textarea
                              rows={3}
                              value={q.caseStudy || ''}
                              onChange={(e) => updateQuestionField(qIdx, 'caseStudy', e.target.value)}
                              placeholder="Shared Case Study / Case Scenario passage shown above this question…"
                              className="w-full border border-blue-200 rounded-md px-2.5 py-2 text-xs bg-white leading-relaxed"
                            />
                          </div>
                        )}
                      </div>

                      <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                        {(q.options || []).map((opt) => {
                          const selected = normalizedAns === opt.id;
                          return (
                            <div
                              key={opt.id}
                              className={`flex items-start gap-2 rounded-lg border p-2.5 ${
                                selected ? 'border-emerald-400 bg-emerald-50/50' : 'border-slate-200 bg-white'
                              }`}
                            >
                              <button
                                type="button"
                                onClick={() => updateQuestionField(qIdx, 'correctOptionId', opt.id)}
                                title={`Mark Option ${opt.id} as Correct Answer`}
                                className={`w-7 h-7 rounded-md text-xs font-bold shrink-0 mt-0.5 transition-colors ${
                                  selected
                                    ? 'bg-emerald-600 text-white'
                                    : 'bg-slate-100 text-slate-700 hover:bg-blue-100'
                                }`}
                              >
                                {opt.id}
                              </button>
                              <textarea
                                rows={opt.text && opt.text.length > 68 ? 2 : 1}
                                value={opt.text}
                                onChange={(e) => updateOptionText(qIdx, opt.id, e.target.value)}
                                placeholder={`Option ${opt.id}`}
                                className="flex-1 text-xs border-0 focus:ring-0 bg-transparent outline-none resize-y leading-relaxed"
                              />
                            </div>
                          );
                        })}
                      </div>

                      <div>
                        <label className="block text-[11px] font-semibold text-slate-500 mb-1">
                          Answer Explanation / Solution (locked for students until quiz window closes)
                        </label>
                        <textarea
                          rows={q.explanation && q.explanation.length > 95 ? 2 : 1}
                          value={q.explanation || ''}
                          onChange={(e) => updateQuestionField(qIdx, 'explanation', e.target.value)}
                          placeholder="Optional explanation / reason from Answer PDF (or add your own)…"
                          className="w-full border border-slate-200 rounded-lg px-3 py-2 text-xs bg-slate-50 resize-y leading-relaxed"
                        />
                      </div>
                    </div>
                  );
                })}
              </div>
            )}

            <div className="flex flex-wrap items-center justify-between gap-3 pt-3 border-t border-slate-200">
              <button
                type="button"
                onClick={addManualQuestion}
                className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-semibold bg-slate-100 hover:bg-slate-200 text-slate-800"
              >
                <Plus className="w-3.5 h-3.5" />
                Add Another Question
              </button>

              <div className="flex items-center gap-2.5">
                <button
                  type="button"
                  disabled={savingQuiz}
                  onClick={() => handleSaveQuiz('draft')}
                  className="px-4 py-2.5 rounded-lg text-sm font-semibold bg-white border border-slate-300 text-slate-800 hover:bg-slate-50 disabled:opacity-50"
                >
                  Save Draft
                </button>
                <button
                  type="button"
                  disabled={savingQuiz}
                  onClick={() => handleSaveQuiz('published')}
                  data-testid="publish-live-quiz-btn"
                  className="inline-flex items-center gap-2 px-5 py-2.5 rounded-lg text-sm font-semibold bg-blue-700 hover:bg-blue-800 text-white disabled:opacity-50"
                >
                  <Send className="w-4 h-4" />
                  {savingQuiz ? 'Publishing…' : editingQuizId ? 'Save & Publish Live Quiz' : 'Publish Live Quiz'}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
