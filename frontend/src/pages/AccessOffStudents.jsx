import { useMemo, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import {
  ArrowLeft,
  Calendar,
  Clock,
  Download,
  FileSpreadsheet,
  FileText,
  History,
  Loader2,
  Power,
  Search,
} from 'lucide-react';
import { toast } from 'sonner';
import { Link } from 'react-router-dom';
import {
  useAccessHistoryReport,
  useAccessOffStudents,
} from '@/api/hooks';
import {
  downloadAccessHistoryPdf,
  setStudentAccess,
} from '@/api/studentAdmin';
import { cn } from '@/utils/format';

const Stat = ({ label, value, sub, tone = 'text-slate-900 dark:text-white' }) => (
  <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4">
    <div className="text-[11px] uppercase tracking-[0.16em] font-semibold text-slate-500 dark:text-slate-400">
      {label}
    </div>
    <div className={cn('mt-1 font-heading text-2xl font-bold', tone)}>
      {value}
    </div>
    {sub ? (
      <div className="mt-1 text-xs text-slate-500 dark:text-slate-400">{sub}</div>
    ) : null}
  </div>
);

function exportRowsToCsv(rows, filename) {
  const headers = [
    'Batch',
    'Group',
    'Student ID',
    'Student Name',
    'Current Status',
    'Pehle Band Tha?',
    'Earlier Blocks Count',
    'Total Times Blocked',
    'Current Block Duration',
    'Total Days Blocked',
    'Total Duration',
    'Current / Last Reason',
    'Last Tracker Date',
    'Days Since Last Tracker',
    'Not Submitted (range)',
    'Leave Days',
    'Absent Days',
    'Range From',
    'Range To',
    'Complete Block Timeline',
  ];
  const esc = (v) => `"${String(v ?? '').replace(/"/g, '""')}"`;
  const lines = [headers.map(esc).join(',')];
  for (const r of rows) {
    const timeline = (r.intervals || [])
      .map(
        (iv) =>
          `#${iv.index}: ${iv.offAtShort || iv.offAtIst} -> ${iv.onAtShort || iv.onAtIst} [${iv.durationLabel}] (${iv.reason || '-'})`,
      )
      .join(' | ');
    lines.push(
      [
        r.batch || '',
        r.group || '',
        r.studentId || '',
        r.name || '',
        r.currentlyOff ? 'OFF' : 'ON (Restored)',
        r.wasBlockedBefore ? 'YES' : 'NO',
        r.previousBlocksCount ?? 0,
        r.timesBlocked ?? 1,
        r.currentBlockLabel || '-',
        r.totalDaysBlocked ?? 0,
        r.totalDurationLabel || '',
        r.accessReason || r.lastReason || '',
        r.lastTrackerLabel || 'Never',
        r.daysSinceLastTrackerLabel || 'Never',
        typeof r.expectedDays === 'number' ? `${r.notSubmittedDays ?? ''}/${r.expectedDays}` : '',
        r.leaveDays ?? '',
        r.absentDays ?? '',
        r.rangeFrom || '',
        r.rangeTo || '',
        timeline,
      ]
        .map(esc)
        .join(','),
    );
  }
  const blob = new Blob([lines.join('\n')], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 3000);
}

const isoDay = (d) => {
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
};
const DAY_MS = 86400000;
const MAX_RANGE_DAYS = 93;

export default function AccessOffStudents() {
  // Submission strip / not-submitted counts are range-driven (default last
  // 20 days) and counted only from each student's tracker start (join date).
  const [dateFrom, setDateFrom] = useState(() => isoDay(new Date(Date.now() - 19 * DAY_MS)));
  const [dateTo, setDateTo] = useState(() => isoDay(new Date()));
  const applyRange = (which, value) => {
    if (!value) return;
    if (which === 'from') {
      let v = value;
      if (v > dateTo) setDateTo(v);
      if ((new Date(v) - new Date(dateTo)) / DAY_MS > MAX_RANGE_DAYS) {
        v = isoDay(new Date(new Date(dateTo).getTime() - MAX_RANGE_DAYS * DAY_MS));
      }
      setDateFrom(v);
    } else {
      let v = value;
      if (v < dateFrom) setDateFrom(v);
      if ((new Date(dateFrom) - new Date(v)) / DAY_MS > MAX_RANGE_DAYS) {
        v = isoDay(new Date(new Date(dateFrom).getTime() + MAX_RANGE_DAYS * DAY_MS));
      }
      setDateTo(v);
    }
  };
  const rangeDays = Math.round((new Date(dateTo) - new Date(dateFrom)) / DAY_MS) + 1;

  const { data: offData, isLoading: offLoading, isError, error, refetch } = useAccessOffStudents({
    from: dateFrom,
    to: dateTo,
  });
  const {
    data: historyReport,
    isLoading: histLoading,
    refetch: refetchHistory,
  } = useAccessHistoryReport({ from: dateFrom, to: dateTo });
  const queryClient = useQueryClient();

  const [tab, setTab] = useState('currently_off'); // 'currently_off' | 'previously_off' | 'all' | 'matrix'
  const [batchFilter, setBatchFilter] = useState('All Batches');
  const [groupFilter, setGroupFilter] = useState('All Groups');
  const [repeatOnly, setRepeatOnly] = useState(false);
  const [search, setSearch] = useState('');
  const [downloadingPdf, setDownloadingPdf] = useState(false);

  const accessMutation = useMutation({
    mutationFn: ({ id, enabled, reason }) =>
      setStudentAccess(id, enabled, reason),
    onSuccess: (_res, vars) => {
      queryClient.invalidateQueries({ queryKey: ['access-off-students'] });
      queryClient.invalidateQueries({ queryKey: ['access-history-report'] });
      queryClient.invalidateQueries({ queryKey: ['students'] });
      queryClient.invalidateQueries({ queryKey: ['tracker'] });
      toast.success(
        vars.enabled
          ? `App access turned ON for ${vars.name}.`
          : `App access turned OFF for ${vars.name}.`,
      );
    },
    onError: (err) => toast.error(err?.message || 'Access could not be changed.'),
  });

  const handleDownloadPdf = async (pdfScope = 'all') => {
    setDownloadingPdf(true);
    try {
      const fname = await downloadAccessHistoryPdf({
        scope: pdfScope,
        batch: batchFilter === 'All Batches' ? '' : batchFilter,
        group: groupFilter === 'All Groups' ? '' : groupFilter,
      });
      toast.success(`Downloaded ${fname}`);
    } catch (err) {
      toast.error(err?.message || 'Could not download PDF report.');
    } finally {
      setDownloadingPdf(false);
    }
  };

  // Fallback gracefully if only /students/access-off responded
  const fallbackCurrOff = useMemo(() => {
    return (offData?.students || []).map((s) => ({
      ...s,
      batch: s.canonicalBatch || s.batch || 'Unassigned Batch',
      group: s.canonicalGroup || s.group || 'Unassigned Group',
      currentlyOff: true,
      wasBlockedBefore: Boolean(s.wasBlockedBefore),
      previousBlocksCount: Number(s.previousBlocksCount || 0),
      timesBlocked: Number(s.timesBlocked || 1),
      currentBlockLabel: s.currentBlockLabel || 'Active',
      totalDaysBlocked: Number(s.totalDaysBlocked || 0),
      totalDurationLabel: s.totalDurationLabel || 'Active',
      lastReason: s.accessReason || '—',
      intervals: s.intervals || [],
    }));
  }, [offData]);

  const currentlyOffStudents = historyReport?.currentlyOffStudents || fallbackCurrOff;
  const previouslyOffStudents = historyReport?.previouslyOffStudents || [];
  const allEverBlockedStudents =
    historyReport?.allEverBlockedStudents || currentlyOffStudents;
  const batchGroupBreakdown = historyReport?.batchGroupBreakdown || [];

  const availableBatches = useMemo(() => {
    const s = new Set(allEverBlockedStudents.map((r) => r.batch).filter(Boolean));
    return ['All Batches', ...Array.from(s)];
  }, [allEverBlockedStudents]);

  const availableGroups = useMemo(() => {
    const s = new Set(allEverBlockedStudents.map((r) => r.group).filter(Boolean));
    return ['All Groups', ...Array.from(s)];
  }, [allEverBlockedStudents]);

  const activeRows = useMemo(() => {
    const source =
      tab === 'previously_off'
        ? previouslyOffStudents
        : tab === 'all'
        ? allEverBlockedStudents
        : currentlyOffStudents;
    const q = search.trim().toLowerCase();
    return source.filter((r) => {
      if (batchFilter !== 'All Batches' && r.batch !== batchFilter) return false;
      if (groupFilter !== 'All Groups' && r.group !== groupFilter) return false;
      if (repeatOnly) {
        const isRepeat = r.currentlyOff ? r.wasBlockedBefore : (r.timesBlocked || 0) > 1;
        if (!isRepeat) return false;
      }
      if (q) {
        const hay = `${r.studentId} ${r.name} ${r.batch} ${r.group} ${r.accessReason || ''} ${r.lastReason || ''}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [
    tab,
    currentlyOffStudents,
    previouslyOffStudents,
    allEverBlockedStudents,
    batchFilter,
    groupFilter,
    repeatOnly,
    search,
  ]);

  const groupedByBatchAndGroup = useMemo(() => {
    const out = [];
    const batchMap = new Map();
    for (const row of activeRows) {
      const bKey = row.batch || 'Unassigned Batch';
      const gKey = row.group || 'Unassigned Group';
      if (!batchMap.has(bKey)) {
        const entry = { batch: bKey, groupsMap: new Map(), groups: [], total: 0, repeats: 0 };
        batchMap.set(bKey, entry);
        out.push(entry);
      }
      const bEntry = batchMap.get(bKey);
      bEntry.total += 1;
      if (row.currentlyOff ? row.wasBlockedBefore : (row.timesBlocked || 0) > 1) {
        bEntry.repeats += 1;
      }
      if (!bEntry.groupsMap.has(gKey)) {
        const gEntry = { group: gKey, rows: [] };
        bEntry.groupsMap.set(gKey, gEntry);
        bEntry.groups.push(gEntry);
      }
      bEntry.groupsMap.get(gKey).rows.push(row);
    }
    return out;
  }, [activeRows]);

  if (offLoading && histLoading) {
    return (
      <div className="space-y-6 p-6">
        <div className="flex items-center justify-between">
          <h2 className="font-heading text-xl font-bold text-slate-900 dark:text-white">
            Access OFF & Block History
          </h2>
          <Link to="/students" className="inline-flex items-center gap-2 text-[#2563EB] font-medium">
            <ArrowLeft className="w-4 h-4" /> Back to students
          </Link>
        </div>
        <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-6 h-64 flex items-center justify-center">
          <Loader2 className="h-8 w-8 animate-spin text-slate-400" />
        </div>
      </div>
    );
  }

  if (isError && !historyReport) {
    return (
      <div className="space-y-6 p-6">
        <div className="flex items-center justify-between">
          <h2 className="font-heading text-xl font-bold text-slate-900 dark:text-white">
            Access OFF Students
          </h2>
          <Link to="/students" className="inline-flex items-center gap-2 text-[#2563EB] font-medium">
            <ArrowLeft className="w-4 h-4" /> Back to students
          </Link>
        </div>
        <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-10 text-center">
          <p className="text-slate-600 dark:text-slate-300">
            {error?.status === 401 ? 'Session expired. Please log in again.' : 'Unable to load blocked students.'}
          </p>
          <button
            onClick={() => {
              refetch();
              refetchHistory();
            }}
            className="mt-4 inline-flex items-center gap-2 text-[#2563EB] font-medium"
          >
            <Clock className="w-4 h-4" /> Retry
          </button>
        </div>
      </div>
    );
  }

  const repeatCurrentlyOff = currentlyOffStudents.filter((s) => s.wasBlockedBefore).length;
  const firstTimeCurrentlyOff = currentlyOffStudents.length - repeatCurrentlyOff;
  const totalIncidents = allEverBlockedStudents.reduce((a, s) => a + (s.timesBlocked || 1), 0);

  return (
    <div className="space-y-6 p-6">
      <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-4">
        <div>
          <h2 className="font-heading text-xl font-bold text-slate-900 dark:text-white">
            Access OFF Students & Complete Block History
          </h2>
          <p className="text-sm text-slate-500 dark:text-slate-400">
            Batch-wise & Group-wise list of currently blocked students, repeat block check (pehle kabhi band tha ya nahi), dates, and total days blocked.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2.5">
          <button
            type="button"
            disabled={downloadingPdf}
            onClick={() => handleDownloadPdf('all')}
            data-testid="download-access-history-pdf"
            className="inline-flex items-center gap-2 h-9 px-3.5 rounded-lg bg-[#2563EB] hover:bg-blue-700 text-white text-xs font-semibold shadow-sm disabled:opacity-60"
          >
            {downloadingPdf ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : (
              <Download className="w-3.5 h-3.5" />
            )}
            {downloadingPdf ? 'Generating PDF…' : 'Download Full PDF (Batch & Group-wise)'}
          </button>

          <button
            type="button"
            disabled={downloadingPdf}
            onClick={() => handleDownloadPdf('currently_off')}
            data-testid="download-currently-off-pdf"
            className="inline-flex items-center gap-1.5 h-9 px-3 rounded-lg border border-rose-200 dark:border-rose-800 bg-rose-50/70 dark:bg-rose-950/30 hover:bg-rose-100/70 text-rose-700 dark:text-rose-300 text-xs font-semibold disabled:opacity-60"
          >
            <FileText className="w-3.5 h-3.5" />
            Currently OFF PDF
          </button>

          <button
            type="button"
            onClick={() =>
              exportRowsToCsv(
                activeRows,
                `UPM_Access_History_${tab}_${new Date().toISOString().slice(0, 10)}.csv`,
              )
            }
            data-testid="export-access-history-csv"
            className="inline-flex items-center gap-1.5 h-9 px-3 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-slate-50 dark:hover:bg-slate-800 text-slate-700 dark:text-slate-200 text-xs font-semibold"
          >
            <FileSpreadsheet className="w-3.5 h-3.5" />
            Export CSV
          </button>

          <Link to="/students" className="inline-flex items-center gap-1.5 text-xs text-[#2563EB] font-semibold ml-1">
            <ArrowLeft className="w-3.5 h-3.5" /> Students
          </Link>
        </div>
      </div>

      <div className="grid grid-cols-2 lg:grid-cols-5 gap-3.5">
        <Stat
          label="Currently Access OFF"
          value={currentlyOffStudents.length}
          sub="Active blocked right now"
          tone="text-rose-600 dark:text-rose-400"
        />
        <Stat
          label="Pehle Bhi Band Tha (Repeat)"
          value={repeatCurrentlyOff}
          sub="Currently OFF + blocked earlier"
          tone="text-amber-600 dark:text-amber-400"
        />
        <Stat
          label="1st Time OFF"
          value={firstTimeCurrentlyOff}
          sub="Blocked for the first time"
          tone="text-[#2563EB]"
        />
        <Stat
          label="Earlier OFF (Now ON)"
          value={previouslyOffStudents.length}
          sub="Blocked in past, now restored"
          tone="text-emerald-600 dark:text-emerald-400"
        />
        <Stat
          label="Total Block Incidents"
          value={totalIncidents}
          sub={`${allEverBlockedStudents.length} unique students`}
        />
      </div>

      {/* Tabs + Filters */}
      <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="inline-flex flex-wrap rounded-lg bg-slate-100 dark:bg-slate-800 p-1 gap-1">
            {[
              { id: 'currently_off', label: `Currently OFF (${currentlyOffStudents.length})` },
              { id: 'previously_off', label: `Earlier OFF · Now ON (${previouslyOffStudents.length})` },
              { id: 'all', label: `All Ever Blocked (${allEverBlockedStudents.length})` },
              { id: 'matrix', label: 'Batch × Group Summary' },
            ].map((t) => (
              <button
                key={t.id}
                type="button"
                onClick={() => setTab(t.id)}
                className={cn(
                  'px-3 py-1.5 rounded-md text-xs font-semibold transition-colors',
                  tab === t.id
                    ? 'bg-white dark:bg-slate-900 text-slate-900 dark:text-white shadow-sm'
                    : 'text-slate-600 dark:text-slate-400 hover:text-slate-900',
                )}
              >
                {t.label}
              </button>
            ))}
          </div>

          {tab !== 'matrix' && (
            <div className="flex flex-wrap items-center gap-2">
              <div className="relative">
                <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-1/2 -translate-y-1/2" />
                <input
                  type="text"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="Search ID, name, reason…"
                  className="h-8 pl-8 pr-3 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-xs text-slate-800 dark:text-slate-200"
                />
              </div>

              <select
                value={batchFilter}
                onChange={(e) => setBatchFilter(e.target.value)}
                aria-label="Filter by Batch"
                className="h-8 px-2.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-xs text-slate-800 dark:text-slate-200"
              >
                {availableBatches.map((b) => (
                  <option key={b} value={b}>
                    {b}
                  </option>
                ))}
              </select>

              <select
                value={groupFilter}
                onChange={(e) => setGroupFilter(e.target.value)}
                aria-label="Filter by Group"
                className="h-8 px-2.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-xs text-slate-800 dark:text-slate-200"
              >
                {availableGroups.map((g) => (
                  <option key={g} value={g}>
                    {g}
                  </option>
                ))}
              </select>

              <label className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-700 dark:text-slate-300 cursor-pointer px-2">
                <input
                  type="checkbox"
                  checked={repeatOnly}
                  onChange={(e) => setRepeatOnly(e.target.checked)}
                  className="rounded border-slate-300"
                />
                Repeat Blocks Only
              </label>

              <div
                className="inline-flex items-center gap-1.5 px-2 h-8 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900"
                data-testid="access-range-filter"
                title="Days not submitted are counted only from each student's join/tracker start"
              >
                <Calendar className="w-3.5 h-3.5 text-slate-400" />
                <label className="text-[11px] font-semibold text-slate-500 dark:text-slate-400">
                  From
                  <input
                    type="date"
                    value={dateFrom}
                    max={dateTo}
                    onChange={(e) => applyRange('from', e.target.value)}
                    aria-label="Range from date"
                    data-testid="access-range-from"
                    className="ml-1 h-6 px-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 text-[11px] text-slate-700 dark:text-slate-200"
                  />
                </label>
                <label className="text-[11px] font-semibold text-slate-500 dark:text-slate-400">
                  To
                  <input
                    type="date"
                    value={dateTo}
                    min={dateFrom}
                    onChange={(e) => applyRange('to', e.target.value)}
                    aria-label="Range to date"
                    data-testid="access-range-to"
                    className="ml-1 h-6 px-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 text-[11px] text-slate-700 dark:text-slate-200"
                  />
                </label>
                <button
                  type="button"
                  onClick={() => {
                    setDateTo(isoDay(new Date()));
                    setDateFrom(isoDay(new Date(Date.now() - 19 * DAY_MS)));
                  }}
                  className="text-[10px] font-bold text-[#2563EB] hover:underline px-1"
                  data-testid="access-range-reset"
                >
                  Last 20d
                </button>
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Batch x Group Matrix View */}
      {tab === 'matrix' ? (
        <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl overflow-hidden">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-[10px] uppercase tracking-[0.16em] font-semibold text-slate-500 dark:text-slate-400 bg-slate-50 dark:bg-slate-800/40 border-b border-slate-200 dark:border-slate-800">
                <th className="px-5 py-3">Batch</th>
                <th className="px-5 py-3">Group</th>
                <th className="px-5 py-3">Currently OFF</th>
                <th className="px-5 py-3">Repeat OFF (Pehle Bhi Band)</th>
                <th className="px-5 py-3">1st Time OFF</th>
                <th className="px-5 py-3">Earlier OFF (Now ON)</th>
                <th className="px-5 py-3">Total Ever Blocked</th>
              </tr>
            </thead>
            <tbody>
              {batchGroupBreakdown.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-5 py-12 text-center text-slate-500">
                    No block history recorded yet.
                  </td>
                </tr>
              ) : (
                batchGroupBreakdown.map((row) => (
                  <tr
                    key={`${row.batch}::${row.group}`}
                    className="border-b border-slate-100 dark:border-slate-800 hover:bg-slate-50/60 dark:hover:bg-slate-800/40"
                  >
                    <td className="px-5 py-3 font-semibold text-slate-900 dark:text-white">{row.batch}</td>
                    <td className="px-5 py-3 text-slate-700 dark:text-slate-300">{row.group}</td>
                    <td className="px-5 py-3 font-bold text-rose-600">{row.currentlyOffCount}</td>
                    <td className="px-5 py-3 font-bold text-amber-600">{row.currentlyOffRepeatCount}</td>
                    <td className="px-5 py-3 text-slate-700 dark:text-slate-300">{row.currentlyOffFirstTimeCount}</td>
                    <td className="px-5 py-3 font-semibold text-emerald-600">{row.previouslyBlockedNowOnCount}</td>
                    <td className="px-5 py-3 font-semibold text-slate-900 dark:text-white">
                      {row.totalEverBlockedCount} ({row.totalBlockIncidents}x)
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      ) : activeRows.length === 0 ? (
        <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-14 text-center text-sm text-slate-500 dark:text-slate-400">
          {tab === 'currently_off'
            ? 'No students with access OFF matching this filter.'
            : 'No student access block records match this filter.'}
        </div>
      ) : (
        <div className="space-y-6">
          {groupedByBatchAndGroup.map((batchBlock) => (
            <div
              key={batchBlock.batch}
              className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl overflow-hidden shadow-sm"
            >
              <div className="px-5 py-3 bg-slate-900 text-white flex flex-wrap items-center justify-between gap-2">
                <div className="font-heading font-bold text-sm tracking-wide">
                  BATCH: {batchBlock.batch}
                </div>
                <div className="flex items-center gap-2 text-xs">
                  <span className="px-2.5 py-0.5 rounded-full bg-white/15 font-semibold">
                    {batchBlock.total} student{batchBlock.total !== 1 ? 's' : ''}
                  </span>
                  {batchBlock.repeats > 0 && (
                    <span className="px-2.5 py-0.5 rounded-full bg-amber-400/20 text-amber-200 font-semibold">
                      {batchBlock.repeats} Repeat Block{batchBlock.repeats !== 1 ? 's' : ''}
                    </span>
                  )}
                </div>
              </div>

              {batchBlock.groups.map((grpBlock) => (
                <div key={grpBlock.group} className="border-t border-slate-200 dark:border-slate-800">
                  <div className="px-5 py-2 bg-blue-50/70 dark:bg-slate-800/70 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
                    <span className="text-xs font-bold text-[#1E3A8A] dark:text-blue-300 uppercase tracking-wider">
                      {batchBlock.batch} → {grpBlock.group} ({grpBlock.rows.length})
                    </span>
                  </div>

                  <div className="overflow-x-auto">
                    <table className="w-full text-sm">
                      <thead>
                        <tr className="text-left text-[10px] uppercase tracking-[0.16em] font-semibold text-slate-500 dark:text-slate-400 bg-slate-50 dark:bg-slate-800/40 border-b border-slate-200 dark:border-slate-800">
                          <th className="px-4 py-2.5">Student</th>
                          <th className="px-4 py-2.5">Pehle Band Tha?</th>
                          <th className="px-4 py-2.5">Times & Days Blocked</th>
                          <th className="px-4 py-2.5">Current / Last Reason</th>
                          <th className="px-4 py-2.5">Complete Block Timeline (Kab Band → Kab Khula → Duration)</th>
                          <th className="px-4 py-2.5 text-right">Action</th>
                        </tr>
                      </thead>
                      <tbody>
                        {grpBlock.rows.map((s) => {
                          const isPending = accessMutation.isPending;
                          const isRepeatCurr = s.currentlyOff && s.wasBlockedBefore;
                          return (
                            <tr
                              key={s.id}
                              className={cn(
                                'border-b border-slate-100 dark:border-slate-800 transition-colors align-top',
                                isRepeatCurr
                                  ? 'bg-amber-50/40 dark:bg-amber-950/15 hover:bg-amber-50/70'
                                  : 'hover:bg-slate-50/60 dark:hover:bg-slate-800/40',
                              )}
                            >
                              <td className="px-4 py-3 min-w-[180px]">
                                <div className="flex items-start gap-2.5">
                                  <span
                                    className={cn(
                                      'grid h-8 w-8 shrink-0 place-items-center rounded-full text-xs font-bold mt-0.5',
                                      s.currentlyOff
                                        ? 'bg-rose-50 text-rose-600 dark:bg-rose-950/50 dark:text-rose-300'
                                        : 'bg-emerald-50 text-emerald-600 dark:bg-emerald-950/50 dark:text-emerald-300',
                                    )}
                                  >
                                    {String(s.name || s.id)
                                      .split(' ')
                                      .map((x) => x[0])
                                      .slice(0, 2)
                                      .join('')}
                                  </span>
                                  <div>
                                    <Link
                                      to={`/students/${s.studentId}`}
                                      className="font-semibold text-slate-900 dark:text-white hover:text-[#2563EB]"
                                    >
                                      {s.name}
                                    </Link>
                                    <div className="text-xs text-slate-500 dark:text-slate-400">
                                      {s.studentId}
                                    </div>
                                    {Array.isArray(s.recentTrackerDays) && s.recentTrackerDays.length > 0 && (
                                      <div
                                        className="mt-1.5 flex items-center gap-1 flex-wrap max-w-[260px]"
                                        title={`Daily Tracker submissions: ${s.rangeFrom || dateFrom} → ${s.rangeTo || dateTo} (counts start from join/tracker start)`}
                                      >
                                        {s.recentTrackerDays.map((d) => {
                                          const dayStatus =
                                            d.status || (d.submitted ? 'submitted' : 'missed');
                                          const statusMeta = {
                                            submitted: {
                                              label: 'Submitted',
                                              dot: 'bg-emerald-100 text-emerald-700 dark:bg-emerald-950/60 dark:text-emerald-300',
                                              glyph: '✓',
                                            },
                                            leave: {
                                              label: 'On leave (excused)',
                                              dot: 'bg-indigo-100 text-indigo-700 dark:bg-indigo-950/60 dark:text-indigo-300',
                                              glyph: 'L',
                                            },
                                            absent: {
                                              label: 'Marked absent (excused)',
                                              dot: 'bg-amber-100 text-amber-700 dark:bg-amber-950/60 dark:text-amber-300',
                                              glyph: 'A',
                                            },
                                            missed: {
                                              label: 'Not submitted',
                                              dot: 'bg-rose-100 text-rose-600 dark:bg-rose-950/50 dark:text-rose-400',
                                              glyph: '×',
                                            },
                                          };
                                          const meta = statusMeta[dayStatus] || statusMeta.missed;
                                          return (
                                            <div
                                              key={d.date}
                                              title={`${d.date} (${d.dow}): ${meta.label}`}
                                              data-testid={`strip-day-${d.date}`}
                                              className="flex flex-col items-center"
                                            >
                                              <span className="text-[9px] leading-none text-slate-400 dark:text-slate-500 mb-0.5">
                                                {d.day}
                                              </span>
                                              <span
                                                className={cn(
                                                  'w-4 h-4 rounded-full inline-flex items-center justify-center text-[10px] font-bold leading-none',
                                                  meta.dot,
                                                )}
                                              >
                                                {meta.glyph}
                                              </span>
                                            </div>
                                          );
                                        })}
                                      </div>
                                    )}
                                  </div>
                                </div>
                              </td>

                              <td className="px-4 py-3 min-w-[165px]">
                                <div className="space-y-1">
                                  <span
                                    className={cn(
                                      'inline-flex items-center px-2 py-0.5 rounded text-[11px] font-bold',
                                      s.currentlyOff
                                        ? 'bg-rose-100 text-rose-700 dark:bg-rose-950/60 dark:text-rose-300'
                                        : 'bg-emerald-100 text-emerald-700 dark:bg-emerald-950/60 dark:text-emerald-300',
                                    )}
                                  >
                                    {s.currentlyOff ? 'CURRENTLY OFF' : 'NOW ON (Restored)'}
                                  </span>
                                  <div>
                                    {s.currentlyOff ? (
                                      s.wasBlockedBefore ? (
                                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-amber-100 text-amber-800 dark:bg-amber-950/60 dark:text-amber-300 text-[11px] font-bold">
                                          <History className="w-3 h-3" /> YES — {s.previousBlocksCount}x Earlier
                                        </span>
                                      ) : (
                                        <span className="text-xs text-slate-500 dark:text-slate-400 font-medium">
                                          No (1st Time OFF)
                                        </span>
                                      )
                                    ) : (
                                      <span className="text-xs font-semibold text-slate-700 dark:text-slate-300">
                                        Blocked {s.timesBlocked}x in past
                                      </span>
                                    )}
                                  </div>
                                </div>
                              </td>

                              <td className="px-4 py-3 min-w-[145px]">
                                <div className="font-bold text-slate-900 dark:text-white text-xs">
                                  {s.timesBlocked} time{s.timesBlocked !== 1 ? 's' : ''} blocked
                                </div>
                                <div className="text-xs text-slate-600 dark:text-slate-300 mt-0.5">
                                  Total: <span className="font-semibold">{s.totalDaysBlocked}d</span> ({s.totalDurationLabel})
                                </div>
                                {typeof s.expectedDays === 'number' && (
                                  <div
                                    className="text-[11px] mt-0.5 font-medium text-slate-500 dark:text-slate-400"
                                    title={`Not submitted in ${s.rangeFrom || dateFrom} → ${s.rangeTo || dateTo}, counted from the student's join/tracker start. Leave/absent days are excused and excluded.`}
                                    data-testid={`not-submitted-${s.studentId}`}
                                  >
                                    Not submitted:{' '}
                                    <span
                                      className={
                                        s.notSubmittedDays > 0
                                          ? 'text-rose-600 dark:text-rose-400 font-bold'
                                          : 'text-emerald-600 dark:text-emerald-400 font-bold'
                                      }
                                    >
                                      {s.notSubmittedDays}
                                    </span>
                                    /{s.expectedDays} days
                                    {rangeDays > s.expectedDays ? ' (since join)' : ''}
                                    {(s.leaveDays || 0) + (s.absentDays || 0) > 0 && (
                                      <span
                                        className="ml-1 font-bold"
                                        data-testid={`excused-${s.studentId}`}
                                      >
                                        <span className="text-indigo-600 dark:text-indigo-400">
                                          L{s.leaveDays || 0}
                                        </span>{' '}
                                        <span className="text-amber-600 dark:text-amber-400">
                                          A{s.absentDays || 0}
                                        </span>
                                      </span>
                                    )}
                                  </div>
                                )}
                                {s.currentlyOff && (
                                  <div className="text-[11px] text-rose-600 dark:text-rose-400 mt-0.5">
                                    Active now: {s.currentBlockLabel}
                                  </div>
                                )}
                              </td>

                              <td className="px-4 py-3 min-w-[160px] max-w-[220px] text-xs text-slate-700 dark:text-slate-300">
                                <div>{s.accessReason || s.lastReason || '—'}</div>
                                <div className="mt-1 text-[11px] font-medium text-slate-500 dark:text-slate-400">
                                  Last Tracker:{' '}
                                  <span
                                    className={
                                      s.daysSinceLastTracker === null ||
                                      s.daysSinceLastTracker === undefined ||
                                      s.daysSinceLastTracker >= 3
                                        ? 'text-rose-600 dark:text-rose-400 font-semibold'
                                        : 'text-slate-700 dark:text-slate-300'
                                    }
                                  >
                                    {s.lastTrackerLabel || 'Never'}
                                    {s.lastTrackerLabel && s.lastTrackerLabel !== 'Never' && s.daysSinceLastTrackerLabel
                                      ? ` (${s.daysSinceLastTrackerLabel})`
                                      : ''}
                                  </span>
                                </div>
                              </td>

                              <td className="px-4 py-3 min-w-[300px]">
                                {s.intervals && s.intervals.length > 0 ? (
                                  <div className="space-y-1">
                                    {s.intervals.map((iv) => (
                                      <div
                                        key={iv.index}
                                        className={cn(
                                          'text-xs rounded px-2 py-1 border',
                                          iv.active
                                            ? 'bg-rose-50/80 border-rose-200 text-rose-900 dark:bg-rose-950/30 dark:border-rose-800 dark:text-rose-200 font-medium'
                                            : 'bg-slate-50 border-slate-200 text-slate-700 dark:bg-slate-800/50 dark:border-slate-700 dark:text-slate-300',
                                        )}
                                      >
                                        <span className="font-bold">#{iv.index}:</span>{' '}
                                        {iv.offAtShort || iv.offAtIst} →{' '}
                                        <span className={cn(iv.active && 'font-bold text-rose-600 dark:text-rose-400')}>
                                          {iv.onAtShort || iv.onAtIst}
                                        </span>{' '}
                                        <span className="font-semibold">[{iv.durationLabel}]</span>
                                        {iv.reason && iv.reason !== '—' ? (
                                          <span className="text-slate-500 dark:text-slate-400"> · {iv.reason}</span>
                                        ) : null}
                                      </div>
                                    ))}
                                  </div>
                                ) : (
                                  <span className="text-xs text-slate-500">
                                    {s.accessUpdatedAt ? `Since ${String(s.accessUpdatedAt).slice(0, 16)}` : '—'}
                                  </span>
                                )}
                              </td>

                              <td className="px-4 py-3 text-right whitespace-nowrap">
                                {s.currentlyOff ? (
                                  <button
                                    type="button"
                                    disabled={isPending}
                                    onClick={() =>
                                      accessMutation.mutate({
                                        id: s.id,
                                        name: s.name,
                                        enabled: true,
                                        reason: '',
                                      })
                                    }
                                    className="inline-flex items-center gap-1.5 h-8 px-3 rounded-lg border border-emerald-200 text-emerald-700 hover:bg-emerald-50 text-xs font-semibold disabled:opacity-50 dark:border-emerald-800 dark:text-emerald-300 dark:hover:bg-emerald-950/30"
                                    data-testid={`access-turn-on-${s.id}`}
                                  >
                                    {isPending ? (
                                      <Loader2 className="w-3.5 h-3.5 animate-spin" />
                                    ) : (
                                      <Power className="w-3.5 h-3.5" />
                                    )}
                                    {isPending ? 'Turning ON…' : 'Turn ON'}
                                  </button>
                                ) : (
                                  <span className="text-xs font-semibold text-emerald-600 dark:text-emerald-400">
                                    Access Active
                                  </span>
                                )}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </div>
              ))}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
