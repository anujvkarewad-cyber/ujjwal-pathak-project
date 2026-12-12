import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, useSearchParams } from 'react-router-dom';
import { Users, CalendarDays, ClipboardList, Trophy, ArrowUpRight, BookOpenCheck } from 'lucide-react';
import { getMissedTrackerReport } from '@/api/tracker';
import { mergeWorkspaceStudentMetrics, workspaceMetricsWindow } from '@/utils/workspaceStudentMetrics';
import { getWorkspaceRoster } from '@/api/mentorWorkspace';
import WorkspaceActions from '@/components/students/WorkspaceActions';
import Tests from '@/pages/Tests';
import Notes from '@/pages/Notes';
import Messages from '@/pages/Messages';
import PasswordReset from '@/pages/PasswordReset';
import { currentBatchNames, workspaceStudents, WORKSPACE_GROUPS } from '@/utils/batchWorkspace';
import StudentTable from '@/components/students/StudentTable';
import MissedTrackerReport from '@/components/tracker/MissedTrackerReport';
import DailyTracker from '@/pages/DailyTracker';
import SolvedQuestions from '@/pages/SolvedQuestions';
import Leaderboard from '@/pages/Leaderboard';

const EMPTY_STUDENTS = Object.freeze([]);

const TABS = [
  ['students', 'Students', Users],
  ['grid', 'Daily tracker · Dates', CalendarDays],
  ['daily', 'Daily submissions', ClipboardList],
  ['solved', 'Solved questions & sheets', BookOpenCheck],
  ['leaderboard', 'Leaderboard', Trophy],
  ['tests', 'Tests', ClipboardList], ['notes', 'Notes', ClipboardList],
  ['messages', 'Messages', ClipboardList], ['announcements', 'Announcements', ClipboardList],
  ['passwords', 'Password reset', ClipboardList],
];
// Only tools without a scoped workspace tab belong in this secondary directory.
const EXISTING_TOOLS = [
  ['/daily-live-quiz', 'Daily Live Quiz'],
  ['/solved-questions', 'Solved questions & sheets'],
  ['/mcq-scores', 'MCQ scores'], ['/notes-inbox', 'Notes inbox'], ['/workbooks', 'Audit & SM workbooks'],
  ['/daily-targets', 'Daily targets'], ['/target-plans', 'Target plans'], ['/reports', 'Reports'],
];
export default function BatchWorkspace() {
  // Never substitute the legacy mock adapter for the owner's current roster.
  const { data, isLoading, error, refetch } = useQuery({
    queryKey: ['workspace-roster'], queryFn: getWorkspaceRoster,
  });
  const students = Array.isArray(data?.students) ? data.students : EMPTY_STUDENTS;
  const batches = useMemo(() => currentBatchNames(students), [students]);
  const [searchParams] = useSearchParams();
  const focused = students.find(s => s.id === searchParams.get('studentId'));
  const [batchSelection, setBatchSelection] = useState(null);
  const [groupSelection, setGroupSelection] = useState(null);
  const defaultBatch = batches.includes(focused?.batch) ? focused.batch : batches[0];
  const defaultGroup = WORKSPACE_GROUPS.some(g => g.key === focused?.groupKey) ? focused.groupKey : 'group1';
  const selectedBatches = useMemo(() => batchSelection === null
    ? (defaultBatch ? [defaultBatch] : [])
    : batchSelection.filter(b => batches.includes(b)), [batchSelection, batches, defaultBatch]);
  const selectedGroups = useMemo(() => groupSelection === null
    ? [defaultGroup]
    : groupSelection.filter(key => WORKSPACE_GROUPS.some(g => g.key === key)), [groupSelection, defaultGroup]);
  const singleBatch = selectedBatches.length === 1 ? selectedBatches[0] : '';
  const singleGroup = selectedGroups.length === 1 ? selectedGroups[0] : '';
  const groupSpec = WORKSPACE_GROUPS.find(g => g.key === singleGroup);
  const singleScope = Boolean(singleBatch && groupSpec);
  const cohortCount = selectedBatches.length * selectedGroups.length;
  const [tab, setTab] = useState('students');
  const [replyDraft, setReplyDraft] = useState(null);
  const metrics = useQuery({
    queryKey: ['workspace-student-metrics', workspaceMetricsWindow()],
    queryFn: () => getMissedTrackerReport({ ...workspaceMetricsWindow(), scope: 'range' }),
    enabled: tab === 'students' && students.length > 0, staleTime: 60000, retry: false,
  });
  const displayStudents = useMemo(() => mergeWorkspaceStudentMetrics(students, metrics.data), [students, metrics.data]);
  const rows = useMemo(() => workspaceStudents(students, selectedBatches, selectedGroups), [students, selectedBatches, selectedGroups]);
  const displayRows = useMemo(() => workspaceStudents(displayStudents, selectedBatches, selectedGroups), [displayStudents, selectedBatches, selectedGroups]);
  const selectedBatchRoster = useMemo(() => students.filter(s => selectedBatches.includes(String(s.batch || '').trim())), [students, selectedBatches]);
  const mappedCount = workspaceStudents(selectedBatchRoster, selectedBatches, WORKSPACE_GROUPS.map(g => g.key)).length;
  const unassignedCount = Math.max(0, selectedBatchRoster.length - mappedCount);
  const studentIds = useMemo(() => rows.map(s => s.id), [rows]);
  const scopeKey = JSON.stringify([selectedBatches, selectedGroups]);

  if (isLoading) return <div role="status" className="p-5 text-slate-500">Loading existing enrollment data…</div>;
  if (error) return <div role="alert" className="rounded-xl border border-rose-200 p-5 text-rose-700">{error.message || 'Current roster could not load.'}<button className="ml-3 underline" onClick={() => refetch()}>Retry</button></div>;
  if (!batches.length) return <div className="rounded-xl border border-slate-200 p-5">No populated batches found in the current roster. No new batch has been created.</div>;
  return <div className="space-y-5" data-testid="batch-workspace">
    <div className="rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900 space-y-4">
      <div className="grid gap-4 md:grid-cols-2">
        <fieldset className="space-y-2">
          <legend className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">Batches</legend>
          <div className="flex flex-wrap gap-2">
            {batches.map(b => {
              const checked = selectedBatches.includes(b);
              const count = workspaceStudents(students, b, selectedGroups).length;
              return <label key={b} className={`inline-flex cursor-pointer items-center gap-2 rounded-lg border px-3 py-2 text-xs ${checked ? 'border-blue-500 bg-blue-50 text-blue-700 dark:bg-blue-500/10 dark:text-blue-300' : 'border-slate-200 text-slate-600 dark:border-slate-700 dark:text-slate-300'}`}>
                <input type="checkbox" aria-label={`Batch ${b}`} checked={checked} onChange={() => setBatchSelection(current => {
                  const selected = current === null ? (defaultBatch ? [defaultBatch] : []) : current.filter(name => batches.includes(name));
                  return checked ? selected.filter(name => name !== b) : [...selected, b];
                })} />
                <span>{b}</span><span className="text-slate-400">{count}</span>
              </label>;
            })}
          </div>
        </fieldset>
        <fieldset className="space-y-2">
          <legend className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">Groups</legend>
          <div className="flex flex-wrap gap-2">
            {WORKSPACE_GROUPS.map(g => {
              const checked = selectedGroups.includes(g.key);
              const count = workspaceStudents(students, selectedBatches, g.key).length;
              return <label key={g.key} className={`inline-flex cursor-pointer items-center gap-2 rounded-lg border px-3 py-2 text-xs ${checked ? 'border-blue-500 bg-blue-50 text-blue-700 dark:bg-blue-500/10 dark:text-blue-300' : 'border-slate-200 text-slate-600 dark:border-slate-700 dark:text-slate-300'}`}>
                <input type="checkbox" aria-label={`Group ${g.label}`} checked={checked} onChange={() => setGroupSelection(current => {
                  const selected = current === null ? [defaultGroup] : current.filter(key => WORKSPACE_GROUPS.some(groupOption => groupOption.key === key));
                  return checked ? selected.filter(key => key !== g.key) : [...selected, g.key];
                })} />
                <span>{g.label}</span><span className="text-slate-400">{count}</span>
              </label>;
            })}
          </div>
        </fieldset>
      </div>
      <div className="flex flex-wrap items-center gap-2 border-t border-slate-100 pt-3 dark:border-slate-800">
        <span className="text-xs text-slate-500">{selectedBatches.length} batch(es) × {selectedGroups.length} group(s) · {cohortCount} selected cohorts · {rows.length} current students</span>
        {(!selectedBatches.length || !selectedGroups.length) && <span role="status" className="text-xs font-medium text-amber-700">Choose at least one batch and one group.</span>}
        {!singleScope && selectedBatches.length > 0 && selectedGroups.length > 0 && <span className="text-xs text-slate-500">Multi-cohort mode: recipient actions and single-cohort-only reports are restricted.</span>}
      </div>
    </div>
    {unassignedCount > 0 && <p role="status" className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">{unassignedCount} current student(s) have an unknown/unassigned group. They are not assigned automatically. Review them in the original Students page.</p>}
    <nav className="flex gap-5 overflow-x-auto border-b border-slate-200 dark:border-slate-800" aria-label="Group workspace">{TABS.map(([key, label, Icon]) => <button key={key} onClick={() => setTab(key)} className={`flex items-center gap-2 whitespace-nowrap border-b-2 py-3 text-sm ${tab === key ? 'border-blue-600 text-blue-600' : 'border-transparent text-slate-500'}`}><Icon className="h-4 w-4" />{label}</button>)}</nav>
    <div key={`${scopeKey}:${tab}`}>
      {tab === 'students' && <>
        {singleScope
          ? <WorkspaceActions initialKind={searchParams.get('action')} batch={singleBatch} group={singleGroup} students={rows} batches={batches} focusStudentId={focused?.id} mode="students" />
          : <p className="rounded-lg border border-blue-100 bg-blue-50 p-3 text-xs text-blue-800 dark:border-blue-900 dark:bg-blue-950/30 dark:text-blue-200">Students below are filtered to the checked cohorts. Narrow to one batch and one group to send messages or transfer students.</p>}
        <StudentTable providedStudents={displayRows} metricsLoading={metrics.isFetching} metricsError={metrics.error || (metrics.data && (metrics.data.rosterSource !== 'Students Sheet') ? new Error('Complete metric sources unavailable') : null)} onRetryMetrics={metrics.refetch} showMetricsSource />
      </>}
      {tab === 'grid' && <MissedTrackerReport scopedStudentIds={studentIds} />}
      {tab === 'daily' && <DailyTracker providedStudents={rows} scopedStudentIds={studentIds} scopedBatch={singleBatch || undefined} scopedGroup={groupSpec?.trackerLabel} hideGrid />}
      {tab === 'solved' && (singleScope
        ? <SolvedQuestions scopedBatch={singleBatch} scopedGroup={groupSpec.trackerLabel} />
        : <p className="rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">Solved-question reports currently support one batch and one group. Select one checkbox in each section to open this report.</p>)}
      {tab === 'tests' && <Tests scopedBatch={singleBatch || undefined} scopedGroup={groupSpec?.trackerLabel} scopedStudentIds={studentIds} disableAuthoring={!singleScope} />}
      {tab === 'notes' && (singleScope
        ? <Notes scopedBatch={singleBatch} scopedGroup={groupSpec.trackerLabel} />
        : <p className="rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">Notes management is limited to one batch and group at a time. Select one checkbox in each section to continue.</p>)}
      {tab === 'messages' && <>
        {singleScope
          ? <WorkspaceActions key={`${singleBatch}|${singleGroup}:${replyDraft?.nonce || 'no-reply'}`} batch={singleBatch} group={singleGroup} students={rows} batches={batches} focusStudentId={replyDraft?.scope === singleBatch + '|' + singleGroup ? replyDraft.studentId : focused?.id} initialText={replyDraft?.scope === singleBatch + '|' + singleGroup ? replyDraft.text : ''} mode="messages" />
          : <p className="rounded-lg border border-blue-100 bg-blue-50 p-3 text-xs text-blue-800 dark:border-blue-900 dark:bg-blue-950/30 dark:text-blue-200">Message history below is filtered to the selected students. Narrow to one batch and group to create a cohort message.</p>}
        <Messages scopedStudentIds={studentIds} />
      </>}
      {tab === 'announcements' && (singleScope
        ? <WorkspaceActions initialKind={searchParams.get('action')} batch={singleBatch} group={singleGroup} students={rows} batches={batches} focusStudentId={focused?.id} mode="announcements" />
        : <p className="rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">Announcements require one batch and group so recipients are explicit. Select one checkbox in each section to continue.</p>)}
      {tab === 'passwords' && <PasswordReset scopedStudentIds={studentIds} />}
      {tab === 'leaderboard' && (singleScope
        ? <Leaderboard scopedBatch={singleBatch} scopedGroup={groupSpec.trackerLabel} />
        : <p className="rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">Leaderboard comparisons are per cohort. Select one batch and one group to view rankings.</p>)}
    </div>
    <section className="rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
      <details><summary className="cursor-pointer font-heading font-semibold">Other mentor tools · global</summary>
      <p className="mt-1 text-xs text-slate-500">Original global pages remain available. Workspace tabs above carry the selected cohort; the global links below do not. Check audience before any write.</p>
      <div className="mt-4 flex flex-wrap gap-3">{EXISTING_TOOLS.map(([to, label]) => <Link key={to} to={to} className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-3 py-2 text-xs text-blue-600 dark:border-slate-700">{label}<ArrowUpRight className="h-3 w-3" /></Link>)}</div>
      </details>
      <p className="mt-4 text-xs text-amber-700">Every transfer/message/announcement requires a server recipient review and explicit confirmation. No automatic retry after an uncertain outcome. Transfer materials access is destination-only; history is preserved.</p>
    </section>
  </div>;
}
