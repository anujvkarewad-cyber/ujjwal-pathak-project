import { useMemo, useState } from 'react';
import {
  BookOpenCheck,
  CalendarDays,
  CalendarOff,
  CheckCircle2,
  Clock3,
  ExternalLink,
  FileImage,
  MinusCircle,
  PlaneTakeoff,
  RefreshCw,
  XCircle,
} from 'lucide-react';
import { useStudentTrackerHistory } from '@/api/hooks';
import { getProofPreviewUrl, resolveMentorProofUrl } from '@/api/tracker';
import { Skeleton } from '@/components/common/Skeleton';
import { cn } from '@/utils/format';

const STATUS_META = {
  present: {
    label: 'Submitted',
    icon: CheckCircle2,
    className: 'bg-emerald-50 text-emerald-700 dark:bg-emerald-500/10 dark:text-emerald-300',
  },
  missed: {
    label: 'Missed',
    icon: XCircle,
    className: 'bg-rose-50 text-rose-700 dark:bg-rose-500/10 dark:text-rose-300',
  },
  leave: {
    label: 'On leave',
    icon: PlaneTakeoff,
    className: 'bg-blue-50 text-blue-700 dark:bg-blue-500/10 dark:text-blue-300',
  },
  absent: {
    label: 'Absent',
    icon: CalendarOff,
    className: 'bg-amber-50 text-amber-700 dark:bg-amber-500/10 dark:text-amber-300',
  },
  not_expected: {
    label: 'Not expected',
    icon: MinusCircle,
    className: 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300',
  },
};

const FILTERS = [
  ['all', 'All'],
  ['present', 'Submitted'],
  ['missed', 'Missed'],
  ['excused', 'Leave / Absent'],
];

const formatDate = (value) => {
  if (!value) return '—';
  const parsed = new Date(`${String(value).slice(0, 10)}T12:00:00`);
  if (Number.isNaN(parsed.getTime())) return value;
  return parsed.toLocaleDateString('en-IN', {
    weekday: 'short',
    day: '2-digit',
    month: 'short',
    year: 'numeric',
  });
};

function ProofPreview({ proofUrl }) {
  const [imageFailed, setImageFailed] = useState(false);
  const href = resolveMentorProofUrl(proofUrl);
  const preview = getProofPreviewUrl(proofUrl);
  if (!href) {
    return <span className="text-xs text-slate-400 dark:text-slate-500">No proof uploaded</span>;
  }
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      className="group inline-flex max-w-full items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2 text-xs font-semibold text-[#2563EB] transition-colors hover:border-blue-300 hover:bg-blue-50 dark:border-slate-700 dark:bg-slate-800/60 dark:text-blue-300 dark:hover:border-blue-500/40 dark:hover:bg-blue-500/10"
      data-testid="tracker-proof-link"
    >
      {preview && !imageFailed ? (
        <img
          src={preview}
          alt="Daily study proof preview"
          loading="lazy"
          onError={() => setImageFailed(true)}
          className="h-14 w-14 rounded-md object-cover ring-1 ring-slate-200 dark:ring-slate-700"
        />
      ) : (
        <span className="grid h-14 w-14 place-items-center rounded-md bg-blue-100 text-blue-600 dark:bg-blue-500/20 dark:text-blue-300">
          <FileImage className="h-6 w-6" />
        </span>
      )}
      <span className="min-w-0">
        <span className="flex items-center gap-1">
          View proof <ExternalLink className="h-3 w-3" />
        </span>
        <span className="mt-0.5 block text-[10px] font-normal text-slate-500 dark:text-slate-400">
          {imageFailed || !preview ? 'Open original file' : 'Open full image'}
        </span>
      </span>
    </a>
  );
}

export default function StudentTrackerHistory({ studentId }) {
  const query = useStudentTrackerHistory(studentId);
  const [filter, setFilter] = useState('all');
  const entries = useMemo(
    () => query.data?.pages.flatMap((page) => page.items || []) || [],
    [query.data],
  );
  const filtered = useMemo(
    () =>
      entries.filter((entry) => {
        if (filter === 'all') return true;
        if (filter === 'excused') return ['leave', 'absent'].includes(entry.status);
        return entry.status === filter;
      }),
    [entries, filter],
  );
  const counts = useMemo(
    () => ({
      present: entries.filter((entry) => entry.status === 'present').length,
      missed: entries.filter((entry) => entry.status === 'missed').length,
      excused: entries.filter((entry) => ['leave', 'absent'].includes(entry.status)).length,
    }),
    [entries],
  );

  return (
    <section
      className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-5 sm:p-6"
      data-testid="student-tracker-history"
    >
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <h3 className="flex items-center gap-2 font-heading text-lg font-bold text-slate-900 dark:text-white">
            <CalendarDays className="h-5 w-5 text-[#2563EB]" /> Daily Tracker submissions
          </h3>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            Date-wise study entries and proof photos. Last 30 days load hoti hain; older history “Load more” se khulegi.
          </p>
        </div>
        {entries.length > 0 && (
          <div className="flex flex-wrap gap-2 text-[11px] font-semibold">
            <span className="rounded-full bg-emerald-50 px-2.5 py-1 text-emerald-700 dark:bg-emerald-500/10 dark:text-emerald-300">
              {counts.present} submitted
            </span>
            <span className="rounded-full bg-rose-50 px-2.5 py-1 text-rose-700 dark:bg-rose-500/10 dark:text-rose-300">
              {counts.missed} missed
            </span>
            <span className="rounded-full bg-blue-50 px-2.5 py-1 text-blue-700 dark:bg-blue-500/10 dark:text-blue-300">
              {counts.excused} leave / absent
            </span>
          </div>
        )}
      </div>

      {entries.length > 0 && (
        <div className="mt-4 flex flex-wrap gap-2" aria-label="Tracker status filter">
          {FILTERS.map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => setFilter(key)}
              data-testid={`tracker-filter-${key}`}
              className={cn(
                'rounded-full border px-3 py-1.5 text-xs font-semibold transition-colors',
                filter === key
                  ? 'border-[#2563EB] bg-[#2563EB] text-white'
                  : 'border-slate-200 text-slate-600 hover:bg-slate-50 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-800',
              )}
            >
              {label}
            </button>
          ))}
        </div>
      )}

      {query.isLoading && (
        <div className="mt-5 space-y-3" data-testid="tracker-history-loading">
          {Array.from({ length: 3 }).map((_, index) => (
            <Skeleton key={index} className="h-28 w-full" />
          ))}
        </div>
      )}

      {query.isError && (
        <div role="alert" className="mt-5 flex flex-wrap items-center gap-3 rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-200">
          <span className="flex-1">{query.error?.message || 'Tracker history could not load.'}</span>
          <button type="button" onClick={() => query.refetch()} className="inline-flex items-center gap-1.5 font-semibold hover:underline">
            <RefreshCw className="h-3.5 w-3.5" /> Retry
          </button>
        </div>
      )}

      {!query.isLoading && !query.isError && entries.length === 0 && (
        <div className="mt-5 rounded-lg border border-dashed border-slate-200 py-10 text-center text-sm text-slate-500 dark:border-slate-700 dark:text-slate-400">
          No tracker history found for this student.
        </div>
      )}

      {filtered.length > 0 && (
        <div className="mt-5 space-y-3">
          {filtered.map((entry) => {
            const meta = STATUS_META[entry.status] || STATUS_META.missed;
            const StatusIcon = meta.icon;
            const solved = Object.entries(entry.solvedQuestions || {});
            return (
              <article
                key={entry.date}
                className="rounded-xl border border-slate-200 p-4 dark:border-slate-800"
                data-testid={`tracker-entry-${entry.date}`}
              >
                <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <h4 className="font-semibold text-slate-900 dark:text-white">{formatDate(entry.date)}</h4>
                      <span className={cn('inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11px] font-bold', meta.className)}>
                        <StatusIcon className="h-3.5 w-3.5" /> {meta.label}
                      </span>
                    </div>
                    <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-500 dark:text-slate-400">
                      <span><b className="text-slate-700 dark:text-slate-200">{entry.hours || 0}h</b> studied</span>
                      {entry.submissionTime && (
                        <span className="inline-flex items-center gap-1"><Clock3 className="h-3.5 w-3.5" /> {entry.submissionTime}</span>
                      )}
                      {entry.attendanceReason && <span>Reason: {entry.attendanceReason}</span>}
                    </div>
                  </div>
                  <ProofPreview proofUrl={entry.mentorProofUrl || entry.proofUrl} />
                </div>

                {(entry.subjects || entry.tomorrowTarget || entry.reason || entry.mentorSupport || solved.length > 0) && (
                  <div className="mt-3 grid gap-2 border-t border-slate-100 pt-3 text-xs text-slate-600 dark:border-slate-800 dark:text-slate-300 sm:grid-cols-2">
                    {entry.subjects && <p><span className="font-semibold text-slate-500 dark:text-slate-400">Subjects:</span> {entry.subjects}</p>}
                    {entry.tomorrowTarget && <p><span className="font-semibold text-slate-500 dark:text-slate-400">Tomorrow target:</span> {entry.tomorrowTarget}</p>}
                    {entry.reason && <p><span className="font-semibold text-slate-500 dark:text-slate-400">Reason:</span> {entry.reason}</p>}
                    {entry.mentorSupport && <p><span className="font-semibold text-slate-500 dark:text-slate-400">Mentor support:</span> {entry.mentorSupport}</p>}
                    {solved.length > 0 && (
                      <div className="sm:col-span-2 flex flex-wrap items-center gap-1.5">
                        <BookOpenCheck className="h-3.5 w-3.5 text-emerald-600" />
                        {solved.map(([subject, detail]) => (
                          <span key={subject} className="rounded bg-emerald-50 px-1.5 py-0.5 font-semibold text-emerald-700 dark:bg-emerald-500/10 dark:text-emerald-300">
                            {subject}: {detail?.count || 0}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </article>
            );
          })}
        </div>
      )}

      {query.hasNextPage && (
        <div className="mt-4 text-center">
          <button
            type="button"
            onClick={() => query.fetchNextPage()}
            disabled={query.isFetchingNextPage}
            data-testid="tracker-load-more"
            className="inline-flex h-9 items-center gap-2 rounded-lg border border-slate-200 px-4 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
          >
            <RefreshCw className={cn('h-3.5 w-3.5', query.isFetchingNextPage && 'animate-spin')} />
            {query.isFetchingNextPage ? 'Loading…' : 'Load older tracker days'}
          </button>
        </div>
      )}
    </section>
  );
}
