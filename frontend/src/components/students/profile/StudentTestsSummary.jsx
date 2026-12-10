import { useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  ClipboardCheck,
  Clock3,
  ExternalLink,
  FileText,
  RefreshCw,
} from 'lucide-react';
import { openTestAnswerSheet } from '@/api/tests';
import { Skeleton } from '@/components/common/Skeleton';
import { cn } from '@/utils/format';

const formatDate = (value) => {
  if (!value) return '—';
  const parsed = new Date(`${String(value).slice(0, 10)}T12:00:00`);
  if (Number.isNaN(parsed.getTime())) return value;
  return parsed.toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' });
};

const formatAttemptAt = (value) => {
  if (!value) return '—';
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  return parsed.toLocaleString('en-IN', {
    day: '2-digit',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
  });
};

function KindBadge({ kind }) {
  const paper = kind === 'paper-test';
  return (
    <span className={cn(
      'rounded-full px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide',
      paper
        ? 'bg-violet-50 text-violet-700 dark:bg-violet-500/10 dark:text-violet-300'
        : 'bg-blue-50 text-blue-700 dark:bg-blue-500/10 dark:text-blue-300',
    )}>
      {paper ? 'Paper' : 'MCQ'}
    </span>
  );
}

function AnswerSheetButton({ answerUrl, testId }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  if (!answerUrl) return null;
  const open = async () => {
    setBusy(true);
    setError('');
    try {
      await openTestAnswerSheet(answerUrl);
    } catch (err) {
      setError(err?.message || 'Could not open answer sheet.');
    } finally {
      setBusy(false);
    }
  };
  return (
    <span className="inline-flex flex-wrap items-center gap-2">
      <button
        type="button"
        onClick={open}
        disabled={busy}
        data-testid={`test-answer-${testId}`}
        className="inline-flex items-center gap-1 text-xs font-semibold text-[#2563EB] hover:underline disabled:opacity-50 dark:text-blue-300"
      >
        <FileText className="h-3.5 w-3.5" /> {busy ? 'Opening…' : 'Answer sheet'} <ExternalLink className="h-3 w-3" />
      </button>
      {error && <span className="text-[11px] text-rose-600 dark:text-rose-300">{error}</span>}
    </span>
  );
}

function TestTitle({ test, pending = false }) {
  return (
    <div className="min-w-0">
      <div className="flex flex-wrap items-center gap-2">
        <h4 className={cn('font-semibold text-slate-900 dark:text-white', pending && 'text-slate-700 dark:text-slate-200')}>
          {test.title}
        </h4>
        <KindBadge kind={test.kind} />
      </div>
      <p className="mt-1 text-[11px] text-slate-500 dark:text-slate-400">
        {[test.subject, formatDate(test.testDate), test.batch, test.audienceGroup].filter(Boolean).join(' · ') || 'Date / audience not recorded'}
      </p>
    </div>
  );
}

export default function StudentTestsSummary({ tests, isLoading = false, error, onRetry }) {
  const given = tests?.given || [];
  const pending = tests?.pending || [];
  const audienceUnknown = tests?.audienceUnknown || [];

  return (
    <section
      className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-5 sm:p-6"
      data-testid="student-tests-summary"
    >
      <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <h3 className="flex items-center gap-2 font-heading text-lg font-bold text-slate-900 dark:text-white">
            <ClipboardCheck className="h-5 w-5 text-[#2563EB]" /> Tests
          </h3>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            Mentor tests is student ne diye hain, aur uske audience ke woh tests jo abhi pending hain.
          </p>
        </div>
        <div className="flex flex-wrap gap-2 text-[11px] font-semibold">
          <span className="rounded-full bg-emerald-50 px-2.5 py-1 text-emerald-700 dark:bg-emerald-500/10 dark:text-emerald-300">
            {given.length} given
          </span>
          <span className="rounded-full bg-amber-50 px-2.5 py-1 text-amber-700 dark:bg-amber-500/10 dark:text-amber-300">
            {pending.length} pending
          </span>
        </div>
      </div>

      {isLoading && (
        <div className="mt-5 space-y-3" data-testid="tests-summary-loading">
          {Array.from({ length: 3 }).map((_, index) => <Skeleton key={index} className="h-20 w-full" />)}
        </div>
      )}

      {error && (
        <div role="alert" className="mt-5 flex flex-wrap items-center gap-3 rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-200">
          <span className="flex-1">{error?.message || 'Test summary could not load.'}</span>
          {onRetry && (
            <button type="button" onClick={onRetry} className="inline-flex items-center gap-1.5 font-semibold hover:underline">
              <RefreshCw className="h-3.5 w-3.5" /> Retry
            </button>
          )}
        </div>
      )}

      {!isLoading && !error && (
        <div className="mt-5 grid gap-5 lg:grid-cols-2">
          <div>
            <div className="mb-2 flex items-center gap-1.5 text-[11px] uppercase tracking-wide font-semibold text-slate-500 dark:text-slate-400">
              <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" /> Given tests
            </div>
            <div className="space-y-2">
              {given.length === 0 ? (
                <div className="rounded-lg border border-dashed border-slate-200 px-4 py-6 text-center text-xs text-slate-500 dark:border-slate-700 dark:text-slate-400">
                  Is student ne abhi koi mentor test submit nahi kiya.
                </div>
              ) : given.map((test) => (
                <article
                  key={test.key || test.testId || test.title}
                  className="rounded-lg border border-slate-200 p-3 dark:border-slate-800"
                  data-testid={`given-test-${test.testId || test.key}`}
                >
                  <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                    <TestTitle test={test} />
                    <div className="shrink-0 text-left sm:text-right">
                      {test.scorePct != null || test.score != null ? (
                        <div className="font-heading text-base font-bold text-slate-900 dark:text-white">
                          {test.score ?? '—'}{test.total ? `/${test.total}` : ''}
                          {test.scorePct != null && (
                            <span className={cn('ml-1.5 text-xs', Number(test.scorePct) >= 60 ? 'text-emerald-600 dark:text-emerald-400' : 'text-amber-600 dark:text-amber-400')}>
                              {test.scorePct}%
                            </span>
                          )}
                        </div>
                      ) : (
                        <div className="text-xs font-semibold text-amber-600 dark:text-amber-400">Marks due</div>
                      )}
                      <div className="mt-1 text-[10px] text-slate-400">
                        {test.attempts || 1} attempt{test.attempts === 1 ? '' : 's'}{test.selfMarks ? ' · self marks' : ''}
                      </div>
                    </div>
                  </div>
                  <div className="mt-2 flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-2 text-[11px] text-slate-500 dark:border-slate-800 dark:text-slate-400">
                    <span className="inline-flex items-center gap-1"><Clock3 className="h-3.5 w-3.5" /> Last attempt: {formatAttemptAt(test.lastAt)}</span>
                    <AnswerSheetButton answerUrl={test.answerUrl} testId={test.testId || test.key} />
                  </div>
                </article>
              ))}
            </div>
          </div>

          <div>
            <div className="mb-2 flex items-center gap-1.5 text-[11px] uppercase tracking-wide font-semibold text-slate-500 dark:text-slate-400">
              <Clock3 className="h-3.5 w-3.5 text-amber-500" /> Pending tests
            </div>
            <div className="space-y-2">
              {pending.length === 0 ? (
                <div className="rounded-lg border border-dashed border-slate-200 px-4 py-6 text-center text-xs text-slate-500 dark:border-slate-700 dark:text-slate-400">
                  Is student ke liye koi assigned test pending nahi hai.
                </div>
              ) : pending.map((test) => (
                <article
                  key={test.key || test.testId || test.title}
                  className="rounded-lg border border-amber-200 bg-amber-50/40 p-3 dark:border-amber-500/30 dark:bg-amber-500/5"
                  data-testid={`pending-test-${test.testId || test.key}`}
                >
                  <div className="flex items-start justify-between gap-3">
                    <TestTitle test={test} pending />
                    <span className="shrink-0 rounded-full bg-amber-100 px-2.5 py-1 text-[10px] font-bold text-amber-700 dark:bg-amber-500/20 dark:text-amber-300">
                      Not submitted
                    </span>
                  </div>
                </article>
              ))}
            </div>

            {audienceUnknown.length > 0 && (
              <div className="mt-3 rounded-lg border border-blue-200 bg-blue-50/50 p-3 text-xs text-blue-800 dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-200" data-testid="test-audience-unknown">
                <p className="flex items-center gap-1.5 font-semibold"><AlertTriangle className="h-3.5 w-3.5" /> Audience not verified</p>
                <p className="mt-1 leading-relaxed">
                  {audienceUnknown.map((test) => test.title).join(', ')} — student ka group sheet mein set nahi hai, isliye ise pending nahi maana gaya.
                </p>
              </div>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
