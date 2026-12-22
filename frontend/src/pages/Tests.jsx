// Tests — mentor view of every student's mentor-test attempts.
// MCQ tests arrive auto-graded; paper tests carry the marks the student
// wrote himself after checking the answer key + marking scheme.
import { useEffect, useMemo, useState } from 'react';
import { Archive, CheckCircle2, ChevronDown, ClipboardCheck, ExternalLink, FileSearch, FileText, PenLine, Search, ShieldAlert, Timer, Users } from 'lucide-react';
import { fetchTestHistory, fetchTestHistoryGroups, notifyMissingSubmissions, openTestAnswerSheet, reopenMissingPaperUploads } from '@/api/tests';
import { listMentorTests } from '@/api/mentorTestsAdmin';
import TestAuthoring from '@/components/tests/TestAuthoring';
import { Skeleton } from '@/components/common/Skeleton';
import { cn } from '@/utils/format';

const fmtDate = (iso) => {
  try {
    return new Date(iso).toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
  } catch {
    return iso;
  }
};

const FILTERS = [
  { key: 'all', label: 'All tests' },
  { key: 'mcq-test', label: 'MCQ tests' },
  { key: 'paper-test', label: 'Paper tests' },
];

// A student's group is shown EXACTLY as the Students sheet writes it - "Group 1",
// "Group 2" or "Both". It is never expanded into "Group 1 + Group 2": that made a
// Group-2 test look like it also contained Group-1 students (owner, 17-Oct-2026).
const groupOf = (r) => (r?.groupText || (r?.groups || []).filter(Boolean).join(' + ')).trim();

// Batch tells who is in the program, the group cell tells which class they sit in.
const whoLabel = (r) => [r?.batch, groupOf(r)].filter(Boolean).join(' · ') || '—';

// The contact information form's WhatsApp number, when the account/Students sheet has
// none. Shown under the name+ID so the mentor can call straight from the roster.
const phoneOf = (r) => String(r?.phone || '').trim();
const phoneHref = (raw) => {
  const digits = String(raw || '').replace(/\D/g, '');
  if (digits.length === 10) return `tel:+91${digits}`;
  if (digits.length === 11 && digits.startsWith('0')) return `tel:+91${digits.slice(1)}`;
  if (digits.length === 12 && digits.startsWith('91')) return `tel:+${digits}`;
  return digits ? `tel:${digits}` : '';
};

// The audience chip repeats the test's own wording, so it can never disagree with the
// upload form. Empty means the test was published to the whole batch.
const scopeLabel = (raw) => String(raw || '').trim() || 'All groups';

// Minimal per-test groups are synthesized from the flat attempt feed if the server's
// roster endpoint is unavailable. This keeps submitted students visible by test without
// pretending we know who is still missing from the audience.
function windowIsFinished(value) {
  const raw = String(value || '').trim();
  if (!raw) return false;
  const normalized = /^\d{4}-\d{2}-\d{2}$/.test(raw) ? `${raw}T23:59:59Z` : raw;
  const end = new Date(normalized);
  return Number.isFinite(end.getTime()) && Date.now() > end.getTime();
}

function fallbackGroupFromTest(meta) {
  const batches = Array.isArray(meta?.batches) ? meta.batches : (meta?.batch ? [meta.batch] : []);
  const buckets = Array.isArray(meta?.groups) ? meta.groups : (meta?.group ? [meta.group] : []);
  const windowEnd = meta?.window_end || meta?.windowEnd || '';
  return {
    key: String(meta?.testId || `title::${String(meta?.title || '').trim().toLowerCase()}`),
    testId: meta?.testId || '', title: meta?.title || 'Untitled test',
    kind: meta?.kind || '', subject: meta?.subject || '', batch: meta?.batch || batches.join(' + '),
    testDate: meta?.test_date || meta?.testDate || '',
    audienceMetadataAvailable: true,
    audienceBatchLabel: batches.length ? batches.join(' + ') : 'All Batches',
    audienceBatches: batches, audienceBuckets: buckets,
    audienceGroup: meta?.group || '', audienceLabel: buckets.join(' + ') || meta?.group || '',
    published: !!meta?.published, knownAudience: false, audienceSize: 0, totalStudents: 0,
    submitted: [], notSubmitted: [], unknownScope: [], outsideAudience: [], noAccess: [],
    groupLabels: [], entryCount: 0, windowStart: meta?.window_start || meta?.windowStart || '',
    windowEnd, isFinished: windowIsFinished(windowEnd), _students: new Map(),
  };
}

function groupAttemptsByTest(entries, testMetadata = []) {
  const byTest = new Map();
  const normalized = (value) => String(value || '').trim().toLowerCase().replace(/\s+/g, ' ');
  const metadataFor = (entry) => {
    const id = String(entry.testId || '').trim().toLowerCase();
    const exactId = testMetadata.find((test) => String(test.testId || '').trim().toLowerCase() === id);
    if (exactId) return exactId;
    const title = normalized(entry.title);
    let candidates = testMetadata.filter((test) => normalized(test.title) === title && title);
    if (candidates.length > 1 && entry.subject) {
      const subject = normalized(entry.subject);
      const sameSubject = candidates.filter((test) => normalized(test.subject) === subject);
      if (sameSubject.length) candidates = sameSubject;
    }
    if (candidates.length > 1 && entry.batch) {
      const batch = normalized(entry.batch);
      const sameBatch = candidates.filter((test) => {
        const batches = Array.isArray(test.batches) ? test.batches : [test.batch].filter(Boolean);
        return batches.some((value) => normalized(value) === batch);
      });
      if (sameBatch.length) candidates = sameBatch;
    }
    return candidates.length === 1 ? candidates[0] : null;
  };

  for (const entry of entries) {
    const title = String(entry.title || 'Untitled test');
    const meta = metadataFor(entry);
    const canonicalId = meta?.testId || entry.testId || '';
    const key = String(canonicalId || `title::${title.trim().toLowerCase()}::${entry.kind || ''}`);
    let group = byTest.get(key);
    if (!group) {
      const batches = Array.isArray(meta?.batches) ? meta.batches : (meta?.batch ? [meta.batch] : []);
      const buckets = Array.isArray(meta?.groups) ? meta.groups : (meta?.group ? [meta.group] : []);
      group = {
        key, testId: canonicalId, title: meta?.title || title, kind: meta?.kind || entry.kind || '',
        subject: meta?.subject || entry.subject || '', batch: entry.batch || meta?.batch || batches.join(' + '),
        testDate: meta?.test_date || entry.testDate || entry.test_date || '',
        audienceMetadataAvailable: !!meta, audienceBatchLabel: meta ? (batches.length ? batches.join(' + ') : 'All Batches') : '',
        audienceBatches: batches, audienceBuckets: buckets, audienceGroup: meta?.group || '',
        audienceLabel: buckets.length ? buckets.join(' + ') : (meta?.group || ''),
        published: !!meta?.published, knownAudience: false, audienceSize: 0, totalStudents: 0,
        submitted: [], notSubmitted: [], unknownScope: [], outsideAudience: [], noAccess: [],
        groupLabels: [], entryCount: 0,
        windowStart: meta?.window_start || meta?.windowStart || '',
        windowEnd: meta?.window_end || meta?.windowEnd || '',
        isFinished: windowIsFinished(meta?.window_end || meta?.windowEnd),
      };
      group._students = new Map();
      byTest.set(key, group);
    }
    group.entryCount += 1;
    const studentId = String(entry.studentId || '');
    if (!studentId) continue;
    let student = group._students.get(studentId);
    if (!student) {
      student = { studentId, studentName: entry.studentName || studentId, batch: entry.batch || '', groupText: entry.groupText || '', attempts: [] };
      group._students.set(studentId, student);
    }
    student.attempts.push(entry);
  }
  // If the grouping API is unavailable, retain published tests even when nobody has
  // submitted yet. This is especially important for closed-window tests: they still
  // need to appear in the finished archive, rather than disappearing with the roster.
  for (const meta of testMetadata) {
    const testId = String(meta?.testId || '').trim();
    if (!meta?.published || !testId) continue;
    const exists = [...byTest.values()].some((group) => String(group.testId || '').trim().toLowerCase() === testId.toLowerCase());
    if (!exists) byTest.set(testId, fallbackGroupFromTest(meta));
  }
  return [...byTest.values()].map((group) => {
    const submitted = [...group._students.values()].map((student) => {
      const attempts = student.attempts.sort((a, b) => String(b.at || '').localeCompare(String(a.at || '')));
      const best = attempts.find((attempt) => attempt.scorePct != null) || attempts[0];
      return {
        studentId: student.studentId, studentName: student.studentName, batch: student.batch,
        groupText: student.groupText, attempts: attempts.length, lastAt: attempts[0]?.at || '',
        score: best?.score ?? null, total: best?.total ?? null, scorePct: best?.scorePct ?? null,
        answerSheetUrl: attempts.find((attempt) => attempt.answerUrl)?.answerUrl || '',
        selfMarks: !!best?.selfMarks, kind: best?.kind || group.kind,
      };
    });
    delete group._students;
    group.submitted = submitted;
    group.totalStudents = submitted.length;
    return group;
  });
}

// A test can be published to several groups at once (the authoring form has checkboxes):
// "Group 1" + "Both" is two selections, not the whole batch and not the Both bucket alone.
// The backend resolves the same arrays, so this only formats what the roster was built from.
const audienceBuckets = (g) => (Array.isArray(g.audienceBuckets) ? g.audienceBuckets : []);
const audienceGroupsText = (g) => {
  const buckets = audienceBuckets(g);
  if (buckets.length) return buckets.join(' + ');
  return scopeLabel(g.audienceLabel || g.audienceGroup);
};
const audienceBatchesText = (g) => {
  const batches = Array.isArray(g.audienceBatches) ? g.audienceBatches : [];
  return batches.length ? batches.join(' + ') : 'All Batches';
};

// A slow analytics or Students-sheet request must not leave the submissions tab
// showing its loading skeleton forever. Resolve the UI request on a deadline;
// the backend's own timeout/fallback still handles the underlying data source.
function withDeadline(promise, ms, label) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`${label} is taking too long. Please refresh and try again.`)), ms);
    Promise.resolve(promise).then(
      (value) => { clearTimeout(timer); resolve(value); },
      (error) => { clearTimeout(timer); reject(error); },
    );
  });
}

function AnswerSheetLink({ url, studentId }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  if (!url) return null;
  const open = async (event) => {
    // openTestAnswerSheet opens the authenticated viewer synchronously from this click.
    event.stopPropagation();
    setBusy(true);
    setError('');
    try {
      await openTestAnswerSheet(url);
    } catch (err) {
      setError(err?.message || 'Could not open answer sheet.');
    } finally {
      setBusy(false);
    }
  };
  return (
    <span className="inline-flex flex-wrap items-center gap-2 mt-0.5">
      <button type="button" onClick={open} disabled={busy}
        data-testid={`answer-sheet-${studentId}`}
        className="inline-flex items-center gap-1 text-[11px] font-semibold text-[#2563EB] hover:underline disabled:opacity-50">
        <FileText className="w-3 h-3" /> {busy ? 'Opening PDF…' : 'View answer PDF'} <ExternalLink className="w-3 h-3" />
      </button>
      {error ? <span className="text-[11px] text-rose-600">{error}</span> : null}
    </span>
  );
}

function RosterRow({ who, tone, right, hint }) {
  return (
    <div className="flex items-start justify-between gap-3 py-1.5 border-b border-slate-100 dark:border-slate-800/60 last:border-0">
      <div className="min-w-0">
        <div className={cn('text-sm font-semibold truncate', tone === 'miss' ? 'text-slate-500 dark:text-slate-400' : 'text-slate-800 dark:text-slate-100')}>
          {who.studentName || who.studentId}
        </div>
        <div className="text-[11px] text-slate-400 truncate">
          {who.studentId} · {whoLabel(who)}
          {groupOf(who) ? (
            <span className={cn('ml-1 font-semibold', tone === 'miss' ? 'text-amber-600 dark:text-amber-400' : 'text-[#2563EB]')}>[{groupOf(who)}]</span>
          ) : (
            <span className="ml-1 font-semibold text-slate-400">{hint || '[no group set]'}</span>
          )}
        </div>
        {phoneOf(who) ? (
          <a
            href={phoneHref(phoneOf(who))}
            onClick={(e) => e.stopPropagation()}
            className="text-[11px] font-medium text-slate-500 dark:text-slate-400 hover:text-[#2563EB] hover:underline"
            data-testid={`phone-${who.studentId}`}
          >
            {phoneOf(who)}
          </a>
        ) : null}
        {who.answerSheetUrl ? <div><AnswerSheetLink url={who.answerSheetUrl} studentId={who.studentId} /></div> : null}
      </div>
      {right ? <div className="text-xs text-slate-500 whitespace-nowrap text-right shrink-0">{right}</div> : null}
    </div>
  );
}

// Batch x group matrix: the mentor's "which batch, which group" answer, one row per
// cohort the test actually went to. Rows expand to the two student lists, so a batch
// mentor can read only his own batch instead of scrolling one flat 300-name roster.
const BUCKET_ORDER = ['Group 1', 'Group 2', 'Both'];

function CohortMatrix({ g, openCell, onToggleCell }) {
  const rows = Array.isArray(g.breakdown) ? g.breakdown : [];
  if (!rows.length) return null;
  // Batches in the order they were built (alphabetical from the backend), groups in the
  // sheet's own order so the columns read identically on every card.
  const batches = [...new Set(rows.map((r) => r.batch))];
  const buckets = BUCKET_ORDER.filter((b) => rows.some((r) => r.bucket === b));
  const cellFor = (batch, bucket) => rows.find((r) => r.batch === batch && r.bucket === bucket);

  return (
    <div className="md:col-span-2" data-testid={`breakdown-${g.key}`}>
      <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-wide font-semibold text-slate-500 mb-1">
        <ClipboardCheck className="w-3.5 h-3.5 text-[#2563EB]" /> Batch × group · {batches.length} batch{batches.length > 1 ? 'es' : ''}
        {buckets.length ? ` · ${buckets.join(' + ')}` : ''}
      </div>
      <div className="overflow-x-auto rounded-lg border border-slate-200 dark:border-slate-800">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-left text-[11px] uppercase tracking-wide text-slate-500 border-b border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-900/60">
              <th className="px-3 py-2 font-semibold">Batch</th>
              {buckets.map((bucket) => <th key={bucket} className="px-3 py-2 font-semibold">{bucket}</th>)}
              <th className="px-3 py-2 font-semibold text-right">Total</th>
            </tr>
          </thead>
          <tbody>
            {batches.map((batch) => {
              const batchTotal = rows.filter((r) => r.batch === batch);
              const submitted = batchTotal.reduce((n, r) => n + (r.submittedCount || 0), 0);
              const size = batchTotal.reduce((n, r) => n + (r.audienceSize || 0), 0);
              return (
                <tr key={batch} className="border-b border-slate-100 dark:border-slate-800/60 last:border-0">
                  <td className="px-3 py-2 font-semibold text-slate-700 dark:text-slate-200 whitespace-nowrap">{batch || 'No batch set'}</td>
                  {buckets.map((bucket) => {
                    const cell = cellFor(batch, bucket);
                    if (!cell) {
                      return <td key={bucket} className="px-3 py-2 text-xs text-slate-300 dark:text-slate-600">—</td>;
                    }
                    const cellKey = `${g.key}|${batch}|${bucket}`;
                    const isOpen = openCell === cellKey;
                    const pending = cell.pendingCount || 0;
                    return (
                      <td key={bucket} className="px-2 py-1.5 align-top">
                        <button
                          type="button"
                          onClick={() => onToggleCell(cellKey)}
                          data-testid={`cohort-${cellKey}`}
                          className="w-full text-left rounded-md px-1.5 py-1 hover:bg-slate-50 dark:hover:bg-slate-800/60"
                        >
                          <span className="text-xs font-bold text-slate-700 dark:text-slate-200">
                            {cell.submittedCount}/{cell.audienceSize}
                          </span>
                          {pending
                            ? <span className="ml-1.5 text-[11px] font-semibold text-amber-600 dark:text-amber-400">{pending} missing</span>
                            : <span className="ml-1.5 text-[11px] font-semibold text-emerald-600 dark:text-emerald-400">all in</span>}
                          <ChevronDown className={cn('inline w-3 h-3 ml-1 text-slate-400 transition-transform', isOpen ? '' : '-rotate-90')} />
                        </button>
                        {isOpen ? (
                          <div className="mt-1 space-y-0.5">
                            {(cell.submitted || []).map((s) => (
                              <div key={s.studentId} className="text-[11px] text-slate-600 dark:text-slate-300">
                                <div className="truncate">
                                  <span className="font-semibold">{s.studentName || s.studentId}</span>
                                  <span className="text-slate-400"> · {s.scorePct != null ? `${s.scorePct}%` : 'marks due'}</span>
                                </div>
                                <div className="text-slate-400 truncate">
                                  {s.studentId}
                                  {phoneOf(s) ? (
                                    <>
                                      {' · '}
                                      <a href={phoneHref(phoneOf(s))} className="font-medium hover:text-[#2563EB] hover:underline">{phoneOf(s)}</a>
                                    </>
                                  ) : null}
                                </div>
                              </div>
                            ))}
                            {(cell.notSubmitted || []).map((s) => (
                              <div key={s.studentId} className="text-[11px] text-amber-600 dark:text-amber-400">
                                <div className="truncate">
                                  <span className="font-semibold">{s.studentName || s.studentId}</span>
                                  <span className="text-amber-500/80"> · not submitted</span>
                                </div>
                                <div className="text-amber-500/80 truncate">
                                  {s.studentId}
                                  {phoneOf(s) ? (
                                    <>
                                      {' · '}
                                      <a href={phoneHref(phoneOf(s))} className="font-medium hover:underline">{phoneOf(s)}</a>
                                    </>
                                  ) : null}
                                </div>
                              </div>
                            ))}
                          </div>
                        ) : null}
                      </td>
                    );
                  })}
                  <td className="px-3 py-2 text-right whitespace-nowrap">
                    <span className="text-xs font-bold text-slate-700 dark:text-slate-200">{submitted}/{size}</span>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <div className="mt-1 text-[11px] text-slate-400">
        Click a cell to see exactly who is in it. A dash means the test was never published to that group.
      </div>
    </div>
  );
}

function GroupCard({ g, open, onToggle, degraded, scoped = false, rosterUnavailable = false }) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState('');
  const [status, setStatus] = useState('');
  const [openCell, setOpenCell] = useState(null);
  const [reopenBusy, setReopenBusy] = useState(false);
  const pending = g.notSubmitted?.length || 0;
  const lateSubmitted = g.lateSubmitted || g.submitted?.filter((s) => s.lateSubmission) || [];
  const regularSubmitted = g.submitted?.filter((s) => !s.lateSubmission) || [];
  const toggleCell = (cellKey) => setOpenCell((current) => (current === cellKey ? null : cellKey));

  const onNotify = async () => {
    if (busy || scoped) { if (scoped) setStatus('Use workspace private messages to follow up only selected cohort students.'); return; }
    setBusy(true);
    setStatus('');
    try {
      const res = await notifyMissingSubmissions(g.key, note.trim());
      const skipped = (res?.noDevice || []).length;
      setStatus(`Pushed to ${res?.sent || 0}/${(g.notSubmitted || []).length}${skipped ? ` · ${skipped} with no registered device` : ''}`);
    } catch (e) {
      setStatus(e?.message || 'Could not send');
    } finally {
      setBusy(false);
    }
  };
  const onReopenUploads = async () => {
    if (reopenBusy || scoped) { if (scoped) setStatus('Reopen uploads from the full mentor test roster.'); return; }
    if (!window.confirm(`Reopen answer-sheet uploads for all ${pending} students still missing? Each access closes after that student submits.`)) return;
    setReopenBusy(true);
    setStatus('');
    try {
      const res = await reopenMissingPaperUploads(g.key);
      setStatus(`Late uploads opened for ${res?.openedCount || 0} missing students.`);
    } catch (e) { setStatus(e?.message || 'Could not reopen uploads'); }
    finally { setReopenBusy(false); }
  };
  const scope = g.knownAudience || g.audienceMetadataAvailable ? audienceGroupsText(g) : '';
  return (
    <div className="border border-slate-200 dark:border-slate-800 rounded-xl bg-white dark:bg-slate-900 overflow-hidden">
      <button type="button" onClick={onToggle} data-testid={`test-group-${g.key}`}
        className="w-full flex items-center gap-3 px-4 py-3 text-left hover:bg-slate-50 dark:hover:bg-slate-800/40">
        <ChevronDown className={cn('w-4 h-4 text-slate-400 shrink-0 transition-transform', open ? '' : '-rotate-90')} />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-semibold text-slate-800 dark:text-slate-100 truncate">{g.title}</span>
            {g.kind === 'paper-test'
              ? <span className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-violet-50 text-violet-700 dark:bg-violet-500/10 dark:text-violet-300">Paper</span>
              : <span className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-blue-50 text-blue-700 dark:bg-blue-500/10 dark:text-blue-300">MCQ</span>}
            {g.batch ? (
              <span className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300">{audienceBatchesText(g)}</span>
            ) : null}
            {scope ? (
              <span className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300">{audienceGroupsText(g)}</span>
            ) : null}
            {degraded ? (
              <span className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-amber-50 text-amber-700 dark:bg-amber-500/10 dark:text-amber-300">sheet not read</span>
            ) : null}
            {g.audienceGroupUnreadable ? (
              <span className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-amber-50 text-amber-700 dark:bg-amber-500/10 dark:text-amber-300"
                title={`The test says group "${(g.audienceUnreadable || []).join(', ') || g.audienceGroup}", which is not one of Group 1 / Group 2 / Both on the Students sheet, so the whole batch is listed.`}>
                group not recognised
              </span>
            ) : null}
          </div>
          <div className="text-[11px] text-slate-400 mt-0.5 truncate">
            {[g.subject, g.testDate, g.batch].filter(Boolean).join(' · ')}
            {g.knownAudience ? ` · ${g.totalStudents} of ${g.audienceSize} submitted` : (g.audienceMetadataAvailable ? ` · ${g.totalStudents} submitted` : '')}
            {g.unknownScope?.length ? ` · ${g.unknownScope.length} unverified` : ''}
          </div>
        </div>
        <div className="flex items-center gap-2 shrink-0">
          {g.knownAudience ? (
            pending
              ? <span className="px-2.5 py-1 rounded-full text-[11px] font-bold bg-amber-50 text-amber-700 dark:bg-amber-500/10 dark:text-amber-300">{pending} did not submit</span>
              : <span className="px-2.5 py-1 rounded-full text-[11px] font-bold bg-emerald-50 text-emerald-700 dark:bg-emerald-500/10 dark:text-emerald-300">everyone in</span>
          ) : (
            <span className="px-2.5 py-1 rounded-full text-[11px] font-semibold bg-slate-100 text-slate-500 dark:bg-slate-800 dark:text-slate-400">{g.audienceMetadataAvailable ? 'roster unavailable' : 'audience unknown'}</span>
          )}
          <span className="text-sm font-bold text-slate-700 dark:text-slate-200 whitespace-nowrap">
            {g.totalStudents}{g.knownAudience ? `/${g.audienceSize}` : ''}
          </span>
        </div>
      </button>

      {open ? (
        <div className="px-4 pb-4 grid md:grid-cols-2 gap-4">
          <div className="md:col-span-2 text-[11px] text-slate-400 leading-snug">
            Roster = the students the Students sheet puts in
            <b> {audienceBatchesText(g)}</b>
            <b> · {audienceGroupsText(g)}</b>
            . A <b>Both</b> student is their own group on the sheet, so a test aimed at
            &#8220;Group 1 + Both&#8221; owes it to both of those buckets — never to Group 2, and never
            written as &#8220;Group 1 + Group 2&#8221;.
          </div>
          <CohortMatrix g={g} openCell={openCell} onToggleCell={toggleCell} />
          <div>
            <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-wide font-semibold text-slate-500 mb-1">
              <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600" /> Submitted · {regularSubmitted.length}
            </div>
            <div className="border border-slate-200 dark:border-slate-800 rounded-lg px-3 py-1">
              {regularSubmitted.length === 0 ? (
                <div className="py-3 text-xs text-slate-400">No regular submissions to show.</div>
              ) : regularSubmitted.map((s) => (
                <RosterRow key={s.studentId} who={s} right={(
                  <div>
                    {s.score == null
                      ? <span className="text-amber-600 dark:text-amber-400 font-semibold">marks due</span>
                      : (
                        <span className="font-bold text-slate-800 dark:text-slate-100">
                          {s.score}{s.total ? `/${s.total}` : ''}
                          {s.scorePct != null ? <span className={cn('ml-1.5 font-bold', s.scorePct >= 60 ? 'text-emerald-600' : 'text-amber-600')}>{s.scorePct}%</span> : null}
                        </span>
                      )}
                    {s.uploadOnly ? <div className="text-[11px] text-emerald-600 font-medium">Answer sheet received · marks pending</div> : null}
                    <div className="text-[11px] text-slate-400 font-normal">
                      {fmtDate(s.lastAt)}{s.attempts > 1 ? ` · ${s.attempts} attempts` : ''}{s.selfMarks ? ' · self marks' : ''}
                    </div>
                  </div>
                )} />
              ))}
            </div>
          </div>
          {lateSubmitted.length ? (
            <div>
              <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-wide font-semibold text-violet-700 dark:text-violet-300 mb-1">
                <CheckCircle2 className="w-3.5 h-3.5" /> Submitted after reopen · {lateSubmitted.length}
              </div>
              <div className="border border-violet-200 dark:border-violet-900/60 rounded-lg px-3 py-1 bg-violet-50/40 dark:bg-violet-950/10">
                {lateSubmitted.map((s) => (
                  <RosterRow key={s.studentId} who={s} right={(
                    <div className="text-right">
                      {s.uploadOnly ? <span className="text-emerald-600 font-semibold">Answer sheet received · marks pending</span> : (
                        <span className="font-bold text-slate-800 dark:text-slate-100">{s.score == null ? 'Submitted' : `${s.score}${s.total ? `/${s.total}` : ''}`}</span>
                      )}
                      {s.answerSheetUrl ? <div><AnswerSheetLink url={s.answerSheetUrl} studentId={s.studentId} /></div> : null}
                      <div className="text-[11px] text-slate-400 font-normal">{fmtDate(s.answerUploadedAt || s.lastAt)}</div>
                    </div>
                  )} />
                ))}
              </div>
            </div>
          ) : null}
          <div>
            <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-wide font-semibold text-slate-500 mb-1">
              <Users className="w-3.5 h-3.5 text-amber-500" /> Still missing · {pending}
            </div>
            <div className="border border-slate-200 dark:border-slate-800 rounded-lg px-3 py-1">
              {!g.knownAudience ? (
                <div className="py-3 text-xs text-slate-400">{rosterUnavailable ? 'The full audience roster could not be loaded. Submitted attempts are shown above; missing students are not guessed.' : 'This record has no test on file, so the audience cannot be worked out — only attempts are listed.'}</div>
              ) : pending === 0 ? (
                <div className="py-3 text-xs text-emerald-600 dark:text-emerald-400 font-semibold">Everyone in the audience has submitted. 🎉</div>
              ) : g.notSubmitted.map((s) => <RosterRow key={s.studentId} who={s} tone="miss" right={(
                <div className="text-right">
                  <span className="text-amber-600 dark:text-amber-400 font-semibold">not submitted</span>
                  {s.answerUploadedAt ? <div className="text-[11px] text-emerald-600">Answer sheet · {fmtDate(s.answerUploadedAt)}</div> : null}
                  {s.answerSheetUrl ? <AnswerSheetLink url={s.answerSheetUrl} studentId={s.studentId} /> : null}
                  {s.lateUploadOpen ? <div className="text-[11px] text-violet-600">Late upload open</div> : null}
                </div>
              )} />)}
            </div>
              {g.knownAudience && pending > 0 ? (
              <div className="mt-2 flex flex-wrap items-center gap-2">
                {g.kind === 'paper-test' ? (
                  <button type="button" data-testid={`reopen-uploads-${g.key}`} disabled={reopenBusy || busy}
                    onClick={onReopenUploads}
                    className="px-3 py-1.5 rounded-lg text-xs font-semibold bg-violet-600 text-white hover:bg-violet-700 disabled:opacity-60">
                    {reopenBusy ? 'Reopening…' : `Reopen uploads for ${pending} missing`}
                  </button>
                ) : null}
                <button
                  type="button"
                  data-testid={`notify-${g.key}`}
                  disabled={busy}
                  onClick={onNotify}
                  className="px-3 py-1.5 rounded-lg text-xs font-semibold bg-[#2563EB] text-white hover:bg-[#1d4ed8] disabled:opacity-60"
                >
                  {busy ? 'Sending…' : `Push these ${pending} student${pending > 1 ? 's' : ''}`}
                </button>
                <input
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                  placeholder="Optional wording (blank = default reminder)"
                  className="flex-1 min-w-[180px] px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 text-xs focus:outline-none focus:ring-2 focus:ring-[#2563EB]/40"
                />
                {status ? <span className="text-[11px] text-slate-500">{status}</span> : null}
              </div>
            ) : null}
            {g.unknownScope?.length ? (
              <div className="mt-2 rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-800/40 px-3 py-2">
                <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-wide font-semibold text-slate-500">
                  <FileSearch className="w-3.5 h-3.5" /> Group not set in the sheet · {g.unknownScope.length}
                </div>
                <div className="mt-1 text-[11px] text-slate-500 leading-snug">
                  This test was aimed at <b>{audienceGroupsText(g)}</b>, and the Students sheet does not say which
                  group these students sit in, so we cannot tell whether it was for them. They are <b>not</b> listed as missing and the push
                  button will not reach them — set their Group cell in the sheet, then refresh.
                </div>
                <div className="mt-1 divide-y divide-slate-100 dark:divide-slate-800/60">
                  {g.unknownScope.map((s) => (
                    <div key={s.studentId} className="py-1 text-xs text-slate-500">
                      <span className="font-semibold text-slate-600 dark:text-slate-300">{s.studentName || s.studentId}</span>
                      <span className="text-slate-400"> · {s.studentId}</span>
                      {s.batch ? <span className="text-slate-400"> · {s.batch}</span> : null}
                    </div>
                  ))}
                </div>
              </div>
            ) : null}
            {g.noAccess?.length ? (
              <div className="mt-2 flex items-start gap-1.5 text-[11px] text-slate-400">
                <ShieldAlert className="w-3.5 h-3.5 mt-px text-slate-400 shrink-0" />
                {g.noAccess.length} student{g.noAccess.length > 1 ? 's' : ''} in this audience {g.noAccess.length > 1 ? 'have' : 'has'} app access switched off, so they are not counted as missing ({g.noAccess.join(', ')}).
              </div>
            ) : null}
          </div>
          {g.outsideAudience?.length ? (
            <div className="md:col-span-2 rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-800/40 px-3 py-2" data-testid={`outside-${g.key}`}>
              <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-wide font-semibold text-slate-500">
                <FileSearch className="w-3.5 h-3.5" /> Submitted, but not in this roster · {g.outsideAudience.length}
              </div>
              <div className="mt-1 text-[11px] text-slate-500 leading-snug">
                The Students sheet puts these students in a different group or batch than this test was published for,
                so they are not counted in the {g.audienceSize} above. Their marks are kept — they are listed here so
                nothing disappears.
              </div>
              <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1">
                {g.outsideAudience.map((s) => (
                  <span key={s.studentId} className="text-[11px] text-slate-500">
                    <b className="text-slate-600 dark:text-slate-300">{s.studentName || s.studentId}</b>
                    {s.groupText ? ` [${s.groupText}]` : ''}
                    {s.scorePct != null ? ` · ${s.scorePct}%` : (s.score == null ? ' · marks due' : ` · ${s.score}`)}
                  </span>
                ))}
              </div>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

function Submissions({ scopedStudentIds } = {}) {
  const [entries, setEntries] = useState([]);
  const [groups, setGroups] = useState([]);
  const [fallbackTests, setFallbackTests] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [filter, setFilter] = useState('all');
  const [query, setQuery] = useState('');
  const [mode, setMode] = useState('byTest');   // 'byTest' | 'flat'
  const [onlyPending, setOnlyPending] = useState(false);
  const [openKey, setOpenKey] = useState(null);
  const [showFinished, setShowFinished] = useState(false);   // collapsed: past tests must not bury live ones
  const [scope, setScope] = useState({ source: 'sheet', note: '' });
  const [groupsLoading, setGroupsLoading] = useState(true);
  const [groupsUnavailable, setGroupsUnavailable] = useState(false);
  const displayMode = mode;

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setGroupsLoading(true);
    setGroupsUnavailable(false);
    setFallbackTests([]);
    setError('');
    const loadFallbackTests = () => withDeadline(listMentorTests(), 12000, 'Test details')
      .then((data) => { if (alive) setFallbackTests(Array.isArray(data?.items) ? data.items : []); })
      .catch(() => {});
    // Read the test catalog independently of roster grouping. The roster can race
    // test publication / Sheets refresh; these records provide only the published
    // audience configuration, never an inferred student roster.
    loadFallbackTests();

    // Render the flat attempt feed as soon as it arrives; do not make it wait for
    // audience grouping, which also reads the external Students sheet.
    withDeadline(fetchTestHistory(), 20000, 'Student submissions')
      .then((data) => {
        if (alive) setEntries((data?.entries || []).filter(e => !scopedStudentIds || scopedStudentIds.includes(e.studentId)));
      })
      .catch((e) => { if (alive) setError(e?.message || 'Could not load test records'); })
      .finally(() => { if (alive) setLoading(false); });

    // The backend may refresh the authoritative Students sheet (up to 25s); allow
    // that bounded read to finish instead of switching to Flat list prematurely.
    withDeadline(fetchTestHistoryGroups(), 35000, 'Submission rosters')
      .then((data) => {
        if (!alive) return;
        if (!Array.isArray(data?.groups)) throw new Error('The submission roster response was invalid.');
        setGroups(data.groups.map(g => scopedStudentIds ? ({ ...g, submitted: (g.submitted || []).filter(s => scopedStudentIds.includes(s.studentId)), notSubmitted: (g.notSubmitted || []).filter(s => scopedStudentIds.includes(s.studentId)), unknownScope: [] }) : g).filter(g => !scopedStudentIds || g.submitted.length || g.notSubmitted.length));
        setScope({ source: data.scopeSource || 'sheet', note: data.scopeNote || '' });
        if (!data.groups.length) {
          setGroupsUnavailable(true);
          loadFallbackTests();
        }
      })
      .catch((e) => {
        if (!alive) return;
        setError((current) => current || e?.message || 'Could not load submission rosters');
        // Keep By test selected and build submitted-only groups from the flat feed;
        // the missing roster must never make existing attempts disappear.
        setGroupsUnavailable(true);
        loadFallbackTests();
      })
      .finally(() => { if (alive) setGroupsLoading(false); });

    return () => { alive = false; };
  }, [scopedStudentIds]);

  const useAttemptFallback = groupsUnavailable || (groups.length === 0 && entries.length > 0);
  const displayedGroups = useMemo(() => {
    if (useAttemptFallback) return groupAttemptsByTest(entries, fallbackTests);
    const norm = (value) => String(value || '').trim().toLowerCase().replace(/\s+/g, ' ');
    return groups.map((group) => {
      if (group.knownAudience || group.audienceMetadataAvailable) return group;
      const id = norm(group.testId);
      const exact = fallbackTests.find((test) => norm(test.testId) === id && id);
      let matches = exact ? [exact] : fallbackTests.filter((test) => norm(test.title) === norm(group.title) && norm(group.title));
      if (matches.length > 1 && group.subject) {
        const narrowed = matches.filter((test) => norm(test.subject) === norm(group.subject));
        if (narrowed.length) matches = narrowed;
      }
      const date = String(group.testDate || '').slice(0, 10);
      if (matches.length > 1 && date) {
        const narrowed = matches.filter((test) => String(test.test_date || '').slice(0, 10) === date);
        if (narrowed.length) matches = narrowed;
      }
      const batch = norm(group.batch);
      if (matches.length > 1 && batch) {
        const narrowed = matches.filter((test) => norm(test.batch) === batch);
        if (narrowed.length) matches = narrowed;
      }
      if (matches.length !== 1) return group;
      const meta = matches[0];
      const batches = Array.isArray(meta.batches) ? meta.batches : (meta.batch ? [meta.batch] : []);
      const buckets = Array.isArray(meta.groups) ? meta.groups : (meta.group ? [meta.group] : []);
      return {
        ...group, title: meta.title || group.title, subject: meta.subject || group.subject,
        batch: group.batch || meta.batch || batches.join(' + '), testDate: meta.test_date || group.testDate,
        audienceMetadataAvailable: true, audienceBatches: batches, audienceBuckets: buckets,
        audienceGroup: meta.group || '', audienceLabel: buckets.join(' + ') || meta.group || '',
        audienceBatchLabel: batches.join(' + ') || 'All Batches',
      };
    });
  }, [useAttemptFallback, entries, groups, fallbackTests]);

  // The flat list comes from the raw attempt feed, which has no group field - borrow
  // the labels from whichever per-test payload is currently available.
  const groupsBySid = useMemo(() => {
    const m = {};
    displayedGroups.forEach((g) => {
      [...(g.submitted || []), ...(g.notSubmitted || [])].forEach((r) => {
        if (r?.studentId && !m[r.studentId]) m[r.studentId] = groupOf(r) ? [groupOf(r)] : [];
      });
    });
    return m;
  }, [displayedGroups]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return entries.filter((e) => {
      if (filter !== 'all' && e.kind !== filter) return false;
      if (!q) return true;
      return [e.studentId, e.studentName, e.title, e.subject, e.batch, ...(groupsBySid[e.studentId] || [])]
        .filter(Boolean)
        .some((v) => String(v).toLowerCase().includes(q));
    });
  }, [entries, filter, query, groupsBySid]);

  const visibleGroups = useMemo(() => {
    const q = query.trim().toLowerCase();
    return displayedGroups.filter((g) => {
      if (filter === 'mcq-test' && g.kind !== 'mcq-test') return false;
      if (filter === 'paper-test' && g.kind !== 'paper-test') return false;
      if (onlyPending && !(g.notSubmitted || []).length) return false;
      if (!q) return true;
      const hay = [g.title, g.subject, g.batch, g.audienceGroup, g.audienceLabel, g.audienceBatchLabel,
        ...(g.audienceBatches || []), ...(g.audienceBuckets || []), ...(g.groupLabels || [])]
        .concat(g.submitted.map((s) => [s.studentId, s.studentName, s.groupText]))
        .concat(g.notSubmitted.map((s) => [s.studentId, s.studentName, s.groupText]))
        .concat((g.unknownScope || []).map((s) => [s.studentId, s.studentName]))
        .flat().filter(Boolean).map((v) => String(v).toLowerCase());
      return hay.some((v) => v.includes(q));
    });
  }, [displayedGroups, filter, onlyPending, query]);

  const pendingTotal = useMemo(() => displayedGroups.reduce((a, g) => a + (g.notSubmitted?.length || 0), 0), [displayedGroups]);

  // Two buckets, not one long list. A test whose window has closed is done: it keeps
  // its rosters (and its question paper still opens), but it must not sit between the
  // live tests a mentor actually acts on. Collapsed by default, so the screen opens on
  // what needs attention. The backend decides "finished" once, so the student app and
  // this screen cannot disagree about which tests are over.
  const { activeGroups, finishedGroups } = useMemo(() => {
    const active = [];
    const finished = [];
    visibleGroups.forEach((g) => (g.isFinished ? finished : active).push(g));
    return { activeGroups: active, finishedGroups: finished };
  }, [visibleGroups]);

  const stats = useMemo(() => {
    const students = new Set(entries.map((e) => e.studentId));
    const pending = entries.filter((e) => e.kind === 'paper-test' && e.score == null).length;
    const mcq = entries.filter((e) => e.kind === 'mcq-test' && e.scorePct != null);
    const avg = mcq.length ? Math.round(mcq.reduce((a, e) => a + e.scorePct, 0) / mcq.length) : null;
    return { total: entries.length, students: students.size, pending, avg };
  }, [entries]);

  return (
    <div className="space-y-5">
      {/* Summary cards */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <div className="border border-slate-200 dark:border-slate-800 rounded-xl bg-white dark:bg-slate-900 p-4">
          <div className="flex items-center gap-2 text-slate-500 text-xs font-semibold uppercase tracking-wide"><ClipboardCheck className="w-4 h-4 text-[#2563EB]" /> Submissions</div>
          <div className="text-2xl font-bold mt-1 text-slate-900 dark:text-white">{loading ? '—' : stats.total}</div>
        </div>
        <div className="border border-slate-200 dark:border-slate-800 rounded-xl bg-white dark:bg-slate-900 p-4">
          <div className="flex items-center gap-2 text-slate-500 text-xs font-semibold uppercase tracking-wide"><Timer className="w-4 h-4 text-emerald-600" /> Students tested</div>
          <div className="text-2xl font-bold mt-1 text-slate-900 dark:text-white">{loading ? '—' : stats.students}</div>
        </div>
        <div className="border border-slate-200 dark:border-slate-800 rounded-xl bg-white dark:bg-slate-900 p-4">
          <div className="flex items-center gap-2 text-slate-500 text-xs font-semibold uppercase tracking-wide"><PenLine className="w-4 h-4 text-amber-500" /> Marks due</div>
          <div className="text-2xl font-bold mt-1 text-slate-900 dark:text-white">{loading ? '—' : stats.pending}</div>
          <div className="text-[11px] text-slate-400 mt-0.5">paper tests awaiting self marks</div>
        </div>
        <div className="border border-slate-200 dark:border-slate-800 rounded-xl bg-white dark:bg-slate-900 p-4">
          <div className="flex items-center gap-2 text-slate-500 text-xs font-semibold uppercase tracking-wide"><FileSearch className="w-4 h-4 text-violet-500" /> Avg MCQ score</div>
          <div className="text-2xl font-bold mt-1 text-slate-900 dark:text-white">{loading ? '—' : stats.avg == null ? '—' : `${stats.avg}%`}</div>
        </div>
      </div>

      {/* View + filters */}
      <div className="flex flex-wrap items-center gap-2">
        <div className="inline-flex rounded-lg border border-slate-200 dark:border-slate-800 overflow-hidden">
          {[{ key: 'byTest', label: 'By test' }, { key: 'flat', label: 'Flat list' }].map((m) => (
            <button
              key={m.key}
              type="button"
              data-testid={`mode-${m.key}`}
              onClick={() => setMode(m.key)}
              className={cn(
                'px-3 py-1.5 text-xs font-semibold transition-colors',
                displayMode === m.key
                  ? 'bg-slate-900 text-white dark:bg-white dark:text-slate-900'
                  : 'bg-white dark:bg-slate-900 text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800/60',
              )}
            >
              {m.label}
            </button>
          ))}
        </div>
        {FILTERS.map((f) => (
          <button
            key={f.key}
            onClick={() => setFilter(f.key)}
            className={cn(
              'px-3 py-1.5 rounded-full text-xs font-semibold border transition-colors',
              filter === f.key
                ? 'bg-[#2563EB] text-white border-[#2563EB]'
                : 'bg-white dark:bg-slate-900 text-slate-600 dark:text-slate-300 border-slate-200 dark:border-slate-800 hover:border-[#2563EB]',
            )}
          >
            {f.label}
          </button>
        ))}
        {displayMode === 'byTest' && displayedGroups.length > 0 ? (
          <button
            type="button"
            onClick={() => setOnlyPending((v) => !v)}
            data-testid="filter-only-pending"
            className={cn(
              'px-3 py-1.5 rounded-full text-xs font-semibold border transition-colors',
              onlyPending
                ? 'bg-amber-500 text-white border-amber-500'
                : 'bg-white dark:bg-slate-900 text-slate-600 dark:text-slate-300 border-slate-200 dark:border-slate-800 hover:border-amber-500',
            )}
          >
            {pendingTotal} still missing{onlyPending ? ' · showing pending tests only' : ''}
          </button>
        ) : null}
        <div className="relative ml-auto">
          <Search className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search student, test, batch, group…"
            className="pl-9 pr-3 py-2 rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 text-sm w-64 focus:outline-none focus:ring-2 focus:ring-[#2563EB]/40"
          />
        </div>
      </div>

      {displayMode === 'byTest' ? (
        <div className="space-y-2.5">
          {!loading && scope.source !== 'sheet' ? (
            <div className="flex items-start gap-2 rounded-xl border border-amber-200 dark:border-amber-500/30 bg-amber-50/70 dark:bg-amber-500/10 px-3 py-2 text-[11px] text-amber-800 dark:text-amber-200">
              <ShieldAlert className="w-3.5 h-3.5 mt-px shrink-0" />
              <span>{scope.note || 'The Students sheet could not be read, so batch and group below come from the app’s own records.'}</span>
            </div>
          ) : null}
          {(groupsLoading || (useAttemptFallback && loading)) && Array.from({ length: 3 }).map((_, i) => (
            <div key={i} className="border border-slate-200 dark:border-slate-800 rounded-xl p-4 bg-white dark:bg-slate-900">
              <Skeleton className="h-5 w-52" />
            </div>
          ))}
          {!groupsLoading && !(useAttemptFallback && loading) && visibleGroups.length === 0 ? (
            <div className="border border-slate-200 dark:border-slate-800 rounded-xl bg-white dark:bg-slate-900 px-4 py-10 text-center text-sm text-slate-500">
              {displayedGroups.length === 0
                ? 'No test submissions yet. Publish a test (or wait for students to sync their attempts) and every test will appear here with its two rosters — who submitted, who still owes one.'
                : 'No test matches this filter.'}
            </div>
          ) : (
            <>
              {activeGroups.map((g) => (
                <GroupCard
                  key={g.key}
                  g={g}
                  open={openKey === g.key}
                  scoped={!!scopedStudentIds}
                  degraded={scope.source !== 'sheet'}
                  rosterUnavailable={useAttemptFallback}
                  onToggle={() => setOpenKey((k) => (k === g.key ? null : g.key))}
                />
              ))}

              {activeGroups.length === 0 && finishedGroups.length > 0 ? (
                <div className="border border-slate-200 dark:border-slate-800 rounded-xl bg-white dark:bg-slate-900 px-4 py-6 text-center text-sm text-slate-500">
                  No live test right now — every published test’s window has closed.
                </div>
              ) : null}

              {finishedGroups.length > 0 ? (
                <section data-testid="finished-tests" className="pt-1">
                  <button
                    type="button"
                    data-testid="toggle-finished"
                    onClick={() => setShowFinished((v) => !v)}
                    aria-expanded={showFinished}
                    className="w-full flex items-center justify-between gap-3 border border-slate-200 dark:border-slate-800 rounded-xl bg-slate-50 dark:bg-slate-900/60 px-4 py-3 text-left hover:bg-slate-100 dark:hover:bg-slate-800/60 transition-colors"
                  >
                    <span className="flex items-center gap-2 min-w-0">
                      <Archive className="w-4 h-4 text-slate-400 shrink-0" />
                      <span className="text-sm font-semibold text-slate-700 dark:text-slate-200">
                        Finished — window closed
                      </span>
                      <span className="text-xs text-slate-400 truncate">
                        {finishedGroups.length} test{finishedGroups.length === 1 ? '' : 's'} · question paper still opens
                      </span>
                    </span>
                    <ChevronDown className={cn('w-4 h-4 text-slate-400 shrink-0 transition-transform', showFinished && 'rotate-180')} />
                  </button>
                  {showFinished ? (
                    <div className="space-y-3 mt-3">
                      {finishedGroups.map((g) => (
                        <GroupCard
                          key={g.key}
                          g={g}
                          open={openKey === g.key}
                          scoped={!!scopedStudentIds}
                          degraded={scope.source !== 'sheet'}
                          rosterUnavailable={useAttemptFallback}
                          onToggle={() => setOpenKey((k) => (k === g.key ? null : g.key))}
                        />
                      ))}
                    </div>
                  ) : null}
                </section>
              ) : null}
            </>
          )}
        </div>
      ) : null}

      {/* Table (flat list) */}
      <div className={cn('border border-slate-200 dark:border-slate-800 rounded-xl overflow-hidden bg-white dark:bg-slate-900', displayMode === 'byTest' && 'hidden')}>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-[11px] uppercase tracking-wide text-slate-500 border-b border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-900/60">
                <th className="px-4 py-3 font-semibold">Student</th>
                <th className="px-4 py-3 font-semibold">Test</th>
                <th className="px-4 py-3 font-semibold">Type</th>
                <th className="px-4 py-3 font-semibold">Marks</th>
                <th className="px-4 py-3 font-semibold">Submitted</th>
              </tr>
            </thead>
            <tbody>
              {loading && Array.from({ length: 4 }).map((_, i) => (
                <tr key={i} className="border-b border-slate-100 dark:border-slate-800/60">
                  <td colSpan={5} className="px-4 py-3"><Skeleton className="h-6 w-full" /></td>
                </tr>
              ))}
              {!loading && filtered.map((e) => {
                const pct = e.total ? Math.round((e.score / e.total) * 100) : null;
                const good = pct != null && pct >= 60;
                return (
                  <tr key={`${e.studentId}-${e.entryId || e.id}`} className="border-b border-slate-100 dark:border-slate-800/60 last:border-0 hover:bg-slate-50 dark:hover:bg-slate-800/40">
                    <td className="px-4 py-3">
                      <div className="font-semibold text-slate-800 dark:text-slate-100">{e.studentName || e.studentId}</div>
                      <div className="text-xs text-slate-400">
                        {e.studentId} · {whoLabel({ batch: e.batch, groupText: groupOf({ groupText: e.groupText, groups: groupsBySid[e.studentId] }) })}
                        {groupOf({ groupText: e.groupText, groups: groupsBySid[e.studentId] }) ? (
                          <span className="ml-1 font-semibold text-[#2563EB]">[{groupOf({ groupText: e.groupText, groups: groupsBySid[e.studentId] })}]</span>
                        ) : null}
                      </div>
                    </td>
                    <td className="px-4 py-3">
                      <div className="font-medium text-slate-700 dark:text-slate-200">{e.title}</div>
                      {e.subject ? <div className="text-xs text-slate-400">{e.subject}</div> : null}
                    </td>
                    <td className="px-4 py-3">
                      {e.kind === 'paper-test' ? (
                        <span className="inline-flex items-center gap-1 px-2 py-1 rounded-full text-[11px] font-semibold bg-violet-50 text-violet-700 dark:bg-violet-500/10 dark:text-violet-300">Paper</span>
                      ) : (
                        <span className="inline-flex items-center gap-1 px-2 py-1 rounded-full text-[11px] font-semibold bg-blue-50 text-blue-700 dark:bg-blue-500/10 dark:text-blue-300">MCQ</span>
                      )}
                    </td>
                    <td className="px-4 py-3">
                      {e.score == null ? (
                        <span className="text-xs font-semibold text-amber-600 dark:text-amber-400">marks due</span>
                      ) : (
                        <div>
                          <span className="font-bold text-slate-800 dark:text-slate-100">{e.score}{e.total ? `/${e.total}` : ''}</span>
                          {pct != null ? <span className={cn('ml-2 text-xs font-bold', good ? 'text-emerald-600' : 'text-amber-600')}>{pct}%</span> : null}
                          {e.kind === 'paper-test' && e.selfMarks ? (
                            <div className="text-[11px] text-violet-600 dark:text-violet-400 font-medium mt-0.5">self-evaluated by student</div>
                          ) : null}
                        </div>
                      )}
                    </td>
                    <td className="px-4 py-3 text-xs text-slate-500 whitespace-nowrap">
                      <div>{fmtDate(e.at)}</div>
                      {Number.isFinite(Number(e.durationSeconds)) && Number(e.durationSeconds) > 0 ? (
                        <div className="mt-1 inline-flex items-center gap-1 text-slate-400"><Timer className="w-3 h-3" />{Math.floor(Number(e.durationSeconds) / 60)}m {Number(e.durationSeconds) % 60}s</div>
                      ) : null}
                    </td>
                  </tr>
                );
              })}
              {!loading && filtered.length === 0 && (
                <tr>
                  <td colSpan={5} className="px-4 py-10 text-center text-sm text-slate-500">
                    {entries.length === 0
                      ? 'No test submissions yet. When students give mentor tests in the app, every attempt — MCQ scores and paper self-evaluation marks — appears here.'
                      : 'No records match this filter.'}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {error ? (
        <div className="border border-rose-200 dark:border-rose-900/60 bg-rose-50/60 dark:bg-rose-500/5 rounded-lg px-4 py-3 text-sm text-rose-700 dark:text-rose-300">
          {error} {error.toLowerCase().includes('roster') ? 'Submitted attempts are still available above; refresh to retry the full roster.' : 'Please refresh to retry.'}
        </div>
      ) : null}
    </div>
  );
}

const TABS = [
  { key: 'authoring', label: 'My tests' },
  { key: 'submissions', label: 'Student submissions' },
];

export default function Tests({ scopedBatch, scopedGroup, scopedStudentIds, disableAuthoring = false } = {}) {
  const [tab, setTab] = useState(disableAuthoring ? 'submissions' : 'authoring');
  useEffect(() => {
    if (disableAuthoring && tab === 'authoring') setTab('submissions');
  }, [disableAuthoring, tab]);

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center gap-2">
        {TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            onClick={() => setTab(t.key)}
            disabled={disableAuthoring && t.key === 'authoring'}
            data-testid={`tab-${t.key}`}
            className={cn(
              'px-3.5 py-2 rounded-lg text-sm font-semibold border transition-colors disabled:cursor-not-allowed disabled:opacity-50',
              tab === t.key
                ? 'bg-[#2563EB] text-white border-[#2563EB]'
                : 'bg-white dark:bg-slate-900 text-slate-600 dark:text-slate-300 border-slate-200 dark:border-slate-800 hover:border-[#2563EB]',
            )}
          >
            {t.label}
          </button>
        ))}
      </div>

      {disableAuthoring && <p className="text-xs text-slate-500">Student submissions are scoped to the checked batch/group cohorts. Select exactly one batch and one group to create a test.</p>}
      {tab === 'authoring' && !disableAuthoring ? (
        <TestAuthoring scopedBatch={scopedBatch} scopedGroup={scopedGroup} />
      ) : (
        <div className="space-y-5">
          <p className="text-xs text-slate-400">
            Every attempt students make in the app — MCQ scores and paper-test self marks — appears below.
          </p>
          <Submissions scopedStudentIds={scopedStudentIds} />
        </div>
      )}
    </div>
  );
}
