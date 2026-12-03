import { useMemo, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, Loader2, Search, ShieldCheck, ShieldOff } from 'lucide-react';
import { toast } from 'sonner';
import { Link } from 'react-router-dom';
import { useExemptions, useSetExemption } from '@/api/hooks';
import { cn } from '@/utils/format';

export const EXEMPTION_SUBJECTS = [
  'Accounts',
  'Law',
  'DT',
  'GST',
  'Costing',
  'Audit',
  'FM',
  'SM',
];

const StatusBadge = ({ state }) => {
  if (state === 'all') {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-amber-700 dark:bg-amber-500/15 dark:text-amber-300">
        <ShieldOff size={11} /> All exempt
      </span>
    );
  }
  if (state === 'partial') {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-blue-100 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-blue-700 dark:bg-blue-500/15 dark:text-blue-300">
        <ShieldCheck size={11} /> Partial
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-slate-100 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-slate-500 dark:bg-slate-800 dark:text-slate-400">
      Submits all
    </span>
  );
};

export default function Exemptions() {
  const { data, isLoading, error } = useExemptions();
  const setExemption = useSetExemption();
  const qc = useQueryClient();
  const [query, setQuery] = useState('');

  // Backend GET /api/student-dashboard/exemptions returns { subjects, items }.
  const rows = useMemo(() => data?.items || [], [data]);
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return rows;
    return rows.filter(
      (r) =>
        (r.studentId || '').toLowerCase().includes(q) ||
        (r.name || '').toLowerCase().includes(q),
    );
  }, [rows, query]);

  const stats = useMemo(() => {
    let all = 0;
    let partial = 0;
    let none = 0;
    rows.forEach((r) => {
      const n = (r.subjects || []).length;
      if (n === EXEMPTION_SUBJECTS.length) all += 1;
      else if (n > 0) partial += 1;
      else none += 1;
    });
    return { total: rows.length, all, partial, none };
  }, [rows]);

  const toggle = async (student, subject) => {
    const current = student.subjects || [];
    const next = current.includes(subject)
      ? current.filter((s) => s !== subject)
      : [...current, subject];
    try {
      await setExemption.mutateAsync({ studentId: student.studentId, subjects: next });
      toast.success(
        next.includes(subject)
          ? `${student.name || student.studentId}: ${subject} marked exempt`
          : `${student.name || student.studentId}: ${subject} removed from exemptions`,
      );
    } catch (err) {
      toast.error(err?.message || 'Could not update exemption');
      qc.invalidateQueries({ queryKey: ['exemptions'] });
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <Link
            to="/"
            className="mb-2 inline-flex items-center gap-1 text-xs font-semibold text-slate-500 hover:text-slate-800 dark:text-slate-400 dark:hover:text-white"
            data-testid="exemptions-back"
          >
            <ArrowLeft size={13} /> Dashboard
          </Link>
          <h1 className="font-heading text-2xl font-bold text-slate-900 dark:text-white">
            Student Exemptions
          </h1>
          <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">
            Per-subject exemptions saved from the student app popup — ticked subjects hide their
            resources and skip submission reminders. Use this before tomorrow's tracker
            block/ask list.
          </p>
        </div>
        <div className="relative w-full max-w-xs">
          <Search
            size={15}
            className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-slate-400"
          />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search ID or name…"
            data-testid="exemptions-search"
            className="w-full rounded-lg border border-slate-200 bg-white py-2 pl-9 pr-3 text-sm text-slate-800 outline-none focus:border-blue-400 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
          />
        </div>
      </div>

      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <div className="rounded-xl border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900">
          <div className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">Students</div>
          <div className="font-heading text-xl font-bold text-slate-900 dark:text-white">{stats.total}</div>
        </div>
        <div className="rounded-xl border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900">
          <div className="text-[11px] font-semibold uppercase tracking-wide text-amber-500">Fully exempt</div>
          <div className="font-heading text-xl font-bold text-slate-900 dark:text-white">{stats.all}</div>
        </div>
        <div className="rounded-xl border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900">
          <div className="text-[11px] font-semibold uppercase tracking-wide text-blue-500">Partial</div>
          <div className="font-heading text-xl font-bold text-slate-900 dark:text-white">{stats.partial}</div>
        </div>
        <div className="rounded-xl border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900">
          <div className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">Submits all</div>
          <div className="font-heading text-xl font-bold text-slate-900 dark:text-white">{stats.none}</div>
        </div>
      </div>

      <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-900">
        {isLoading ? (
          <div className="flex items-center justify-center gap-2 p-10 text-sm text-slate-500">
            <Loader2 size={16} className="animate-spin" /> Loading exemptions…
          </div>
        ) : error ? (
          <div className="p-10 text-center text-sm text-red-500">
            {error?.message || 'Could not load exemptions.'}
          </div>
        ) : filtered.length === 0 ? (
          <div className="p-10 text-center text-sm text-slate-500">No students match.</div>
        ) : (
          <table className="min-w-full text-sm">
            <thead>
              <tr className="border-b border-slate-200 text-left text-[11px] uppercase tracking-wide text-slate-400 dark:border-slate-800">
                <th className="px-4 py-3 font-semibold">Student</th>
                {EXEMPTION_SUBJECTS.map((s) => (
                  <th key={s} className="px-2 py-3 text-center font-semibold">
                    {s}
                  </th>
                ))}
                <th className="px-3 py-3 font-semibold">Status</th>
              </tr>
            </thead>
            <tbody>
              {filtered.map((student) => {
                const subjects = student.subjects || [];
                const state =
                  subjects.length === EXEMPTION_SUBJECTS.length
                    ? 'all'
                    : subjects.length > 0
                      ? 'partial'
                      : 'none';
                return (
                  <tr
                    key={student.studentId}
                    className="border-b border-slate-100 last:border-0 dark:border-slate-800/60"
                    data-testid={`exemption-row-${student.studentId}`}
                  >
                    <td className="px-4 py-2.5">
                      <div className="font-semibold text-slate-800 dark:text-white">
                        {student.name || student.studentId}
                      </div>
                      <div className="text-[11px] text-slate-400">
                        {student.studentId}
                        {student.batch ? ` · ${student.batch}` : ''}
                        {student.group ? ` · ${student.group}` : ''}
                      </div>
                    </td>
                    {EXEMPTION_SUBJECTS.map((subject) => {
                      const checked = subjects.includes(subject);
                      const busy =
                        setExemption.isPending &&
                        setExemption.variables?.studentId === student.studentId;
                      return (
                        <td key={subject} className="px-2 py-2.5 text-center">
                          <button
                            type="button"
                            disabled={busy}
                            aria-label={`${subject} exemption for ${student.studentId}`}
                            data-testid={`exempt-${student.studentId}-${subject}`}
                            onClick={() => toggle(student, subject)}
                            className={cn(
                              'inline-flex h-6 w-6 items-center justify-center rounded-md border text-xs font-bold transition',
                              checked
                                ? 'border-amber-400 bg-amber-400/20 text-amber-600 dark:text-amber-300'
                                : 'border-slate-200 bg-white text-slate-300 hover:border-slate-300 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-600',
                              busy && 'opacity-50',
                            )}
                          >
                            {checked ? '✓' : ''}
                          </button>
                        </td>
                      );
                    })}
                    <td className="px-3 py-2.5">
                      <StatusBadge state={state} />
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
