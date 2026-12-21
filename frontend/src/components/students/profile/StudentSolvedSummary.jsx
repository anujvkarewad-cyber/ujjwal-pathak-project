import { useMemo } from 'react';
import {
  BookOpenCheck,
  CheckCircle2,
  Clock3,
  ExternalLink,
  FileText,
  Files,
  LockKeyhole,
  Flame,
  ListChecks,
  RefreshCw,
} from 'lucide-react';
import { useStudentSolvedHistory } from '@/api/hooks';
import { openSolvedChapterMaterial, resolveMentorProofUrl } from '@/api/tracker';
import { Skeleton } from '@/components/common/Skeleton';
import { cn } from '@/utils/format';

const formatDate = (value) => {
  if (!value) return '—';
  const parsed = new Date(`${String(value).slice(0, 10)}T12:00:00`);
  if (Number.isNaN(parsed.getTime())) return value;
  return parsed.toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' });
};

const todayIst = () => {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Kolkata',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).formatToParts(new Date());
  const value = Object.fromEntries(parts.map((part) => [part.type, part.value]));
  return `${value.year}-${value.month}-${value.day}`;
};

function ProofLink({ url, label = 'View proof' }) {
  const href = resolveMentorProofUrl(url);
  if (!href) return <span className="text-[11px] text-slate-400">No proof</span>;
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      className="inline-flex items-center gap-1 text-xs font-semibold text-[#2563EB] hover:underline dark:text-blue-300"
    >
      <FileText className="h-3.5 w-3.5" /> {label} <ExternalLink className="h-3 w-3" />
    </a>
  );
}

function MiniStat({ icon: Icon, label, value, tone = 'text-slate-900 dark:text-white' }) {
  return (
    <div className="rounded-lg bg-slate-50 p-3 dark:bg-slate-800/40">
      <div className="flex items-center gap-1.5 text-[10px] uppercase tracking-[0.12em] font-semibold text-slate-500 dark:text-slate-400">
        <Icon className="h-3.5 w-3.5" /> {label}
      </div>
      <div className={cn('mt-1 font-heading text-xl font-bold', tone)}>{value}</div>
    </div>
  );
}

export default function StudentSolvedSummary({
  studentId,
  solved,
  isLoading = false,
  error,
  onRetry,
}) {
  const historyQuery = useStudentSolvedHistory(studentId);
  const chapters = solved?.assignedChapters || [];
  const entries = useMemo(
    () => historyQuery.data?.pages.flatMap((page) => page.items || []) || [],
    [historyQuery.data],
  );
  const today = useMemo(todayIst, []);

  return (
    <section
      className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-5 sm:p-6"
      data-testid="student-solved-summary"
    >
      <div>
        <h3 className="flex items-center gap-2 font-heading text-lg font-bold text-slate-900 dark:text-white">
          <BookOpenCheck className="h-5 w-5 text-[#2563EB]" /> Solved Questions &amp; Chapters
        </h3>
        <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
          Mentor-assigned chapters ka submission status aur student ki date-wise solved-sheet history.
        </p>
      </div>

      {isLoading && (
        <div className="mt-5 space-y-3" data-testid="solved-summary-loading">
          {Array.from({ length: 3 }).map((_, index) => <Skeleton key={index} className="h-20 w-full" />)}
        </div>
      )}

      {error && (
        <div role="alert" className="mt-5 flex flex-wrap items-center gap-3 rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-200">
          <span className="flex-1">{error?.message || 'Solved summary could not load.'}</span>
          {onRetry && (
            <button type="button" onClick={onRetry} className="inline-flex items-center gap-1.5 font-semibold hover:underline">
              <RefreshCw className="h-3.5 w-3.5" /> Retry
            </button>
          )}
        </div>
      )}

      {!isLoading && !error && solved && (
        <>
          <div className="mt-5 grid grid-cols-2 gap-2 lg:grid-cols-4">
            <MiniStat icon={ListChecks} label="Questions solved" value={solved.totalQuestions || 0} tone="text-[#2563EB] dark:text-blue-300" />
            <MiniStat icon={Files} label="Proof sheets" value={solved.totalSheets || 0} />
            <MiniStat icon={CheckCircle2} label="Chapters done" value={solved.chaptersCompleted || 0} tone="text-emerald-600 dark:text-emerald-400" />
            <MiniStat icon={Flame} label="Day streak" value={solved.streak || 0} tone="text-amber-600 dark:text-amber-400" />
          </div>

          <div className="mt-6">
            <div className="mb-2 flex items-center justify-between gap-2">
              <h4 className="text-[11px] uppercase tracking-wide font-semibold text-slate-500 dark:text-slate-400">Assigned chapters</h4>
              <span className="text-[11px] text-slate-400">{solved.chaptersPending || 0} pending</span>
            </div>
            {chapters.length === 0 ? (
              <div className="rounded-lg border border-dashed border-slate-200 px-4 py-6 text-center text-xs text-slate-500 dark:border-slate-700 dark:text-slate-400">
                Is student ke batch/group ke liye koi chapter assigned nahi hai.
              </div>
            ) : (
              <div className="space-y-2">
                {chapters.map((chapter) => {
                  const overdue = !chapter.submitted && chapter.dueDate && chapter.dueDate < today;
                  const status = chapter.submitted ? 'Submitted' : overdue ? 'Overdue' : 'Pending';
                  return (
                    <article
                      key={chapter.chapterId}
                      className="rounded-lg border border-slate-200 p-3 dark:border-slate-800"
                      data-testid={`solved-chapter-${chapter.chapterId}`}
                    >
                      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                        <div className="min-w-0">
                          <div className="flex flex-wrap items-center gap-2">
                            <h5 className="font-semibold text-slate-900 dark:text-white">{chapter.chapterName}</h5>
                            <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-bold text-slate-600 dark:bg-slate-800 dark:text-slate-300">
                              {chapter.subject}
                            </span>
                            <span className={cn(
                              'rounded-full px-2 py-0.5 text-[10px] font-bold',
                              chapter.submitted
                                ? 'bg-emerald-50 text-emerald-700 dark:bg-emerald-500/10 dark:text-emerald-300'
                                : overdue
                                  ? 'bg-rose-50 text-rose-700 dark:bg-rose-500/10 dark:text-rose-300'
                                  : 'bg-amber-50 text-amber-700 dark:bg-amber-500/10 dark:text-amber-300',
                            )}>
                              {status}
                            </span>
                          </div>
                          <p className="mt-1 text-[11px] text-slate-500 dark:text-slate-400">
                            {chapter.questionsSolved || 0}{chapter.targetQuestions ? `/${chapter.targetQuestions}` : ''} questions
                            {chapter.dueDate ? ` · Due ${formatDate(chapter.dueDate)}` : ''}
                            {chapter.submittedDate ? ` · Submitted ${formatDate(chapter.submittedDate)}` : ''}
                          </p>
                          {(chapter.hasQuestionPaper || chapter.hasAnswerKey) && (
                            <div className="mt-2 flex flex-wrap items-center gap-2">
                              {chapter.hasQuestionPaper && chapter.questionPaperUrl && (
                                <button
                                  type="button"
                                  onClick={() => openSolvedChapterMaterial(chapter.chapterId, 'question')}
                                  className="inline-flex items-center gap-1.5 rounded-md border border-blue-200 bg-blue-50 px-2.5 py-1.5 text-xs font-semibold text-blue-700 hover:bg-blue-100 dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-300"
                                  data-testid={`solved-question-paper-${chapter.chapterId}`}
                                >
                                  <FileText className="h-3.5 w-3.5" /> Question Paper <ExternalLink className="h-3 w-3" />
                                </button>
                              )}
                              {chapter.hasAnswerKey && chapter.answerUnlocked && chapter.answerKeyUrl && (
                                <button
                                  type="button"
                                  onClick={() => openSolvedChapterMaterial(chapter.chapterId, 'answer')}
                                  className="inline-flex items-center gap-1.5 rounded-md border border-emerald-200 bg-emerald-50 px-2.5 py-1.5 text-xs font-semibold text-emerald-700 hover:bg-emerald-100 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300"
                                  data-testid={`solved-answer-key-${chapter.chapterId}`}
                                >
                                  <FileText className="h-3.5 w-3.5" /> Answer Key <ExternalLink className="h-3 w-3" />
                                </button>
                              )}
                              {chapter.hasAnswerKey && !chapter.answerUnlocked && (
                                <span className="inline-flex items-center gap-1.5 rounded-md bg-slate-100 px-2.5 py-1.5 text-xs text-slate-500 dark:bg-slate-800 dark:text-slate-400" data-testid={`solved-answer-key-locked-${chapter.chapterId}`}>
                                  <LockKeyhole className="h-3.5 w-3.5" /> Answer key unlocks after submission
                                </span>
                              )}
                              {chapter.answerKeyText && chapter.answerUnlocked && (
                                <div className="w-full rounded-md bg-emerald-50 p-2 text-xs text-emerald-800 dark:bg-emerald-500/10 dark:text-emerald-200" data-testid={`solved-answer-text-${chapter.chapterId}`}>
                                  <b>Answer key:</b> {chapter.answerKeyText}
                                </div>
                              )}
                            </div>
                          )}
                        </div>
                        <ProofLink url={chapter.mentorProofUrl || chapter.proofUrl} />
                      </div>
                    </article>
                  );
                })}
              </div>
            )}
          </div>

          <div className="mt-6">
            <div className="mb-2 flex items-center gap-1.5 text-[11px] uppercase tracking-wide font-semibold text-slate-500 dark:text-slate-400">
              <Clock3 className="h-3.5 w-3.5" /> Daily solved history
            </div>
            {historyQuery.isLoading && (
              <div className="space-y-2">
                {Array.from({ length: 2 }).map((_, index) => <Skeleton key={index} className="h-20 w-full" />)}
              </div>
            )}
            {historyQuery.isError && (
              <div role="alert" className="flex flex-wrap items-center gap-3 rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-200">
                <span className="flex-1">{historyQuery.error?.message || 'Solved history could not load.'}</span>
                <button type="button" onClick={() => historyQuery.refetch()} className="inline-flex items-center gap-1.5 font-semibold hover:underline">
                  <RefreshCw className="h-3.5 w-3.5" /> Retry
                </button>
              </div>
            )}
            {!historyQuery.isLoading && !historyQuery.isError && entries.length === 0 && (
              <div className="rounded-lg border border-dashed border-slate-200 px-4 py-6 text-center text-xs text-slate-500 dark:border-slate-700 dark:text-slate-400">
                Abhi koi solved-sheet submission nahi hui.
              </div>
            )}
            <div className="space-y-2">
              {entries.map((entry) => (
                <article key={entry.date} className="rounded-lg border border-slate-200 p-3 dark:border-slate-800" data-testid={`solved-entry-${entry.date}`}>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h5 className="font-semibold text-slate-900 dark:text-white">{formatDate(entry.date)}</h5>
                    <span className="rounded-full bg-emerald-50 px-2.5 py-0.5 text-[11px] font-bold text-emerald-700 dark:bg-emerald-500/10 dark:text-emerald-300">
                      {entry.totalSolved} questions
                    </span>
                  </div>
                  <div className="mt-2 space-y-1.5">
                    {(entry.items || []).map((item, index) => (
                      <div key={`${item.subject}-${item.chapterId || item.sheetName || index}`} className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-600 dark:text-slate-300">
                        <span>
                          <b className="text-slate-800 dark:text-slate-100">{item.subject}</b>
                          {item.sheetName ? ` · ${item.sheetName}` : ''}
                          <span className="ml-1 font-semibold text-emerald-700 dark:text-emerald-300">{item.count} Qs</span>
                        </span>
                        <ProofLink url={item.mentorProofUrl || item.proofUrl} />
                      </div>
                    ))}
                  </div>
                </article>
              ))}
            </div>
            {historyQuery.hasNextPage && (
              <div className="mt-3 text-center">
                <button
                  type="button"
                  onClick={() => historyQuery.fetchNextPage()}
                  disabled={historyQuery.isFetchingNextPage}
                  data-testid="solved-load-more"
                  className="inline-flex h-9 items-center gap-2 rounded-lg border border-slate-200 px-4 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
                >
                  <RefreshCw className={cn('h-3.5 w-3.5', historyQuery.isFetchingNextPage && 'animate-spin')} />
                  {historyQuery.isFetchingNextPage ? 'Loading…' : 'Load older solved history'}
                </button>
              </div>
            )}
          </div>
        </>
      )}
    </section>
  );
}
