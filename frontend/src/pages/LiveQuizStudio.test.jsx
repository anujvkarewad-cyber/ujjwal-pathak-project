import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import LiveQuizStudio from './LiveQuizStudio';
import {
  createMentorLiveQuiz,
  listMentorLiveQuizzes,
  parseLiveQuizAnswerPdf,
  parseLiveQuizPdf,
  resetTestStudentAttempt,
  updateLiveQuizSettings,
} from '@/api/liveQuiz';

jest.mock('@/api/liveQuiz', () => ({
  listMentorLiveQuizzes: jest.fn(),
  parseLiveQuizPdf: jest.fn(),
  parseLiveQuizAnswerPdf: jest.fn(),
  createMentorLiveQuiz: jest.fn(),
  patchMentorLiveQuiz: jest.fn(),
  publishMentorLiveQuiz: jest.fn(),
  resetTestStudentAttempt: jest.fn(),
  updateLiveQuizSettings: jest.fn(),
  getMentorLiveQuiz: jest.fn(),
  getMentorLiveQuizResults: jest.fn(),
  deleteMentorLiveQuiz: jest.fn(),
}));

const flush = async () => {
  await act(async () => {
    await new Promise((r) => setTimeout(r, 0));
  });
};

describe('LiveQuizStudio', () => {
  let container;
  let root;

  beforeEach(() => {
    global.IS_REACT_ACT_ENVIRONMENT = true;
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    jest.clearAllMocks();
    listMentorLiveQuizzes.mockResolvedValue({
      ok: true,
      settings: {
        rolloutMode: 'ump0000_only',
        testStudentIds: ['UMP0000'],
        defaultMaxParticipants: 300,
      },
      quizzes: [
        {
          quizId: 'LQ-20261128-AAA111',
          title: 'Daily MCQ — Audit SA 200',
          group: 'Group 1',
          subject: 'Audit',
          windowStart: '2026-11-28T20:00:00+05:30',
          windowEnd: '2026-11-28T20:30:00+05:30',
          durationMinutes: 30,
          questionCount: 10,
          totalMarks: 10,
          maxParticipants: 300,
          joinedCount: 0,
          submittedCount: 0,
          ump0000Attempted: true,
          status: 'published',
          phase: 'upcoming',
        },
      ],
    });
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
  });

  test('renders UMP0000 Live Test Gate, 300 seat badge, and Reset UMP0000 control', async () => {
    await act(async () => {
      root.render(<LiveQuizStudio />);
    });
    await flush();

    expect(container.textContent).toContain('UMP0000 Live Test Gate Active');
    expect(container.textContent).toContain('Up to 300 Concurrent Seats');
    expect(container.textContent).toContain('Daily MCQ — Audit SA 200');
    expect(container.textContent).toContain('Group 1');

    const resetBtn = [...container.querySelectorAll('button')].find((b) =>
      b.textContent.includes('Reset UMP0000')
    );
    expect(resetBtn).toBeTruthy();

    resetTestStudentAttempt.mockResolvedValueOnce({ ok: true, deletedCount: 1 });
    await act(async () => {
      resetBtn.click();
    });
    await flush();
    expect(resetTestStudentAttempt).toHaveBeenCalledWith('LQ-20261128-AAA111', 'UMP0000');
  });

  test('uploads a Daily MCQ PDF, displays extracted questions, and publishes group-wise quiz', async () => {
    parseLiveQuizPdf.mockResolvedValueOnce({
      ok: true,
      pageCount: 2,
      questionCount: 1,
      missingAnswerCount: 0,
      questions: [
        {
          id: 'Q1',
          prompt: 'Which standard deals with Audit Documentation?',
          options: [
            { id: 'A', text: 'SA 200' },
            { id: 'B', text: 'SA 230' },
            { id: 'C', text: 'SA 240' },
            { id: 'D', text: 'SA 315' },
          ],
          correctOptionId: 'B',
          explanation: 'SA 230 governs Audit Documentation.',
          marks: 1,
        },
      ],
    });
    createMentorLiveQuiz.mockResolvedValueOnce({ ok: true, quiz: { quizId: 'LQ-NEW' } });

    await act(async () => {
      root.render(<LiveQuizStudio />);
    });
    await flush();

    const composerTab = container.querySelector('[data-testid="new-live-quiz-tab"]');
    await act(async () => {
      composerTab.click();
    });

    const fileInput = container.querySelector('input[type="file"]');
    const fakePdf = new File(['%PDF-1.4'], 'Audit-SA230-Daily.pdf', { type: 'application/pdf' });
    await act(async () => {
      Object.defineProperty(fileInput, 'files', { value: [fakePdf] });
      fileInput.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await flush();

    expect(parseLiveQuizPdf).toHaveBeenCalled();
    expect(container.textContent).toContain('All answer keys matched');
    expect(container.querySelector('textarea').value).toContain('Audit Documentation');

    const publishBtn = container.querySelector('[data-testid="publish-live-quiz-btn"]');
    await act(async () => {
      publishBtn.click();
    });
    await flush();

    expect(createMentorLiveQuiz).toHaveBeenCalledWith(
      expect.objectContaining({
        group: 'Group 1',
        maxParticipants: 300,
        status: 'published',
      })
    );
  });

  it('supports uploading Questions PDF first and separate Answer Key PDF second', async () => {
    parseLiveQuizPdf.mockResolvedValueOnce({
      ok: true,
      pageCount: 1,
      questionCount: 1,
      missingAnswerCount: 1,
      questions: [
        {
          id: 'Q1',
          prompt: 'Which standard deals with Fraud?',
          options: [
            { id: 'A', text: 'SA 200' },
            { id: 'B', text: 'SA 240' },
            { id: 'C', text: 'SA 300' },
            { id: 'D', text: 'SA 500' },
          ],
          correctOptionId: '',
          explanation: '',
          marks: 1,
        },
      ],
    });
    parseLiveQuizAnswerPdf.mockResolvedValueOnce({
      ok: true,
      answerPageCount: 1,
      questionCount: 1,
      matchedAnswerCount: 1,
      missingAnswerCount: 0,
      questions: [
        {
          id: 'Q1',
          prompt: 'Which standard deals with Fraud?',
          options: [
            { id: 'A', text: 'SA 200' },
            { id: 'B', text: 'SA 240' },
            { id: 'C', text: 'SA 300' },
            { id: 'D', text: 'SA 500' },
          ],
          correctOptionId: 'B',
          explanation: 'SA 240 governs Auditor responsibilities relating to Fraud.',
          marks: 1,
        },
      ],
    });

    await act(async () => {
      root.render(<LiveQuizStudio />);
    });
    await flush();

    const composerTab = container.querySelector('[data-testid="new-live-quiz-tab"]');
    await act(async () => {
      composerTab.click();
    });

    const qInput = container.querySelector('[data-testid="upload-daily-mcq-pdf-label"] input[type="file"]');
    const qFile = new File(['%PDF-1.4'], 'Questions_Only.pdf', { type: 'application/pdf' });
    await act(async () => {
      Object.defineProperty(qInput, 'files', { value: [qFile] });
      qInput.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await flush();

    expect(parseLiveQuizPdf).toHaveBeenCalled();
    expect(container.textContent).toContain('1 question(s) waiting for Answer Key');

    const aInput = container.querySelector('[data-testid="upload-answer-key-pdf-label"] input[type="file"]');
    const aFile = new File(['%PDF-1.4'], 'Answers_Only.pdf', { type: 'application/pdf' });
    await act(async () => {
      Object.defineProperty(aInput, 'files', { value: [aFile] });
      aInput.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await flush();

    expect(parseLiveQuizAnswerPdf).toHaveBeenCalled();
    expect(container.textContent).toContain('All answer keys matched');
  });

  it('preserves extracted Case Study passages and sends selected Per-Question Timer', async () => {
    parseLiveQuizPdf.mockResolvedValueOnce({
      ok: true,
      pageCount: 2,
      questionCount: 1,
      missingAnswerCount: 0,
      questions: [
        {
          id: 'Q1',
          caseTitle: 'Case Scenario 1',
          caseStudy: 'Apex Ltd. realized USD 2,50,000 from export of services.',
          prompt: 'Which account can be opened without interest?',
          options: [
            { id: 'A', text: 'RFC Account' },
            { id: 'B', text: 'EEFC Account' },
            { id: 'C', text: 'NRE Account' },
            { id: 'D', text: 'SNRR Account' },
          ],
          correctOptionId: 'B',
          explanation: 'EEFC account is non-interest bearing.',
          marks: 2,
        },
      ],
    });
    createMentorLiveQuiz.mockResolvedValueOnce({ ok: true, quiz: { quizId: 'LQ-CASE' } });

    await act(async () => {
      root.render(<LiveQuizStudio />);
    });
    await flush();

    const composerTab = container.querySelector('[data-testid="new-live-quiz-tab"]');
    await act(async () => {
      composerTab.click();
    });

    const qInput = container.querySelector('[data-testid="upload-daily-mcq-pdf-label"] input[type="file"]');
    const qFile = new File(['%PDF-1.4'], 'FEMA_Case_Scenario.pdf', { type: 'application/pdf' });
    await act(async () => {
      Object.defineProperty(qInput, 'files', { value: [qFile] });
      qInput.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await flush();

    expect(container.textContent).toContain('Case Scenario 1');
    // Prompt remains the first textarea in DOM order
    expect(container.querySelector('textarea').value).toContain('Which account can be opened');

    const timerSelect = container.querySelector('[data-testid="question-timer-select"]');
    await act(async () => {
      timerSelect.value = '120';
      timerSelect.dispatchEvent(new Event('change', { bubbles: true }));
    });

    const publishBtn = container.querySelector('[data-testid="publish-live-quiz-btn"]');
    await act(async () => {
      publishBtn.click();
    });
    await flush();

    expect(createMentorLiveQuiz).toHaveBeenCalledWith(
      expect.objectContaining({
        questionTimeSeconds: 120,
        questions: [
          expect.objectContaining({
            caseTitle: 'Case Scenario 1',
            caseStudy: 'Apex Ltd. realized USD 2,50,000 from export of services.',
            correctOptionId: 'B',
          }),
        ],
      })
    );
  });

  it('auto-queues an Answer Key PDF uploaded into Step 1A and pairs it with the next Questions PDF', async () => {
    parseLiveQuizPdf
      .mockResolvedValueOnce({
        ok: false,
        detectedAsAnswerKeyPdf: true,
        detectedAnswerCount: 17,
        questionCount: 0,
        questions: [],
        warnings: [],
      })
      .mockResolvedValueOnce({
        ok: true,
        extractionMethod: 'solved_questions_mcq',
        pageCount: 9,
        questionCount: 1,
        matchedAnswerCount: 1,
        missingAnswerCount: 0,
        questions: [
          {
            id: 'Q1',
            number: 6,
            prompt: 'Calculate closing stock value for 2,000 kg at ₹140 per kg.',
            options: [
              { id: 'A', text: '₹2,80,000' },
              { id: 'B', text: '₹3,08,000' },
              { id: 'C', text: '₹2,52,000' },
              { id: 'D', text: '₹3,36,000' },
            ],
            correctOptionId: 'A',
            explanation: 'Closing stock: 2,000 × ₹140 = ₹2,80,000',
            marks: 1,
          },
        ],
      });

    await act(async () => {
      root.render(<LiveQuizStudio />);
    });
    await flush();

    const composerTab = container.querySelector('[data-testid="new-live-quiz-tab"]');
    await act(async () => {
      composerTab.click();
    });

    const qInput = container.querySelector('[data-testid="upload-daily-mcq-pdf-label"] input[type="file"]');
    const ansPdfFirst = new File(['%PDF-1.4'], 'AS 2 mcq ans.pdf', { type: 'application/pdf' });
    await act(async () => {
      Object.defineProperty(qInput, 'files', { value: [ansPdfFirst], configurable: true });
      qInput.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await flush();

    expect(container.textContent).toContain('automatically queued in Step 1B');

    const qPdfSecond = new File(['%PDF-1.4'], 'AS 2 Summary Questions.pdf', { type: 'application/pdf' });
    await act(async () => {
      Object.defineProperty(qInput, 'files', { value: [qPdfSecond], configurable: true });
      qInput.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await flush();

    expect(parseLiveQuizPdf).toHaveBeenLastCalledWith(
      qPdfSecond,
      expect.objectContaining({ answerFile: ansPdfFirst })
    );
    expect(container.textContent).toContain('Auto-converted 1 solved topic-wise question');
  });

  it('auto-fits durationMinutes to per-question pace (15x15s = 4m, not 30m) and sends lobbyMinutes & answerReleaseMode', async () => {
    const fifteenQs = Array.from({ length: 15 }, (_, idx) => ({
      id: `Q${idx + 1}`,
      prompt: `Question ${idx + 1} stem`,
      options: [
        { id: 'A', text: 'Opt A' },
        { id: 'B', text: 'Opt B' },
        { id: 'C', text: 'Opt C' },
        { id: 'D', text: 'Opt D' },
      ],
      correctOptionId: 'B',
      explanation: 'Exp',
      marks: 1,
    }));
    parseLiveQuizPdf.mockResolvedValueOnce({
      ok: true,
      pageCount: 3,
      questionCount: 15,
      missingAnswerCount: 0,
      questions: fifteenQs,
    });
    createMentorLiveQuiz.mockResolvedValueOnce({ ok: true, quiz: { quizId: 'LQ-15S' } });

    await act(async () => {
      root.render(<LiveQuizStudio />);
    });
    await flush();

    await act(async () => {
      container.querySelector('[data-testid="new-live-quiz-tab"]').click();
    });

    const qInput = container.querySelector('[data-testid="upload-daily-mcq-pdf-label"] input[type="file"]');
    const qFile = new File(['%PDF-1.4'], 'Rapid_15Q.pdf', { type: 'application/pdf' });
    await act(async () => {
      Object.defineProperty(qInput, 'files', { value: [qFile], configurable: true });
      qInput.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await flush();

    const timerSelect = container.querySelector('[data-testid="question-timer-select"]');
    await act(async () => {
      timerSelect.value = '15';
      timerSelect.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await flush();

    const lobbySelect = container.querySelector('[data-testid="lobby-minutes-select"]');
    await act(async () => {
      lobbySelect.value = '15';
      lobbySelect.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await flush();

    expect(container.textContent).toContain('No 30m wait');

    await act(async () => {
      container.querySelector('[data-testid="publish-live-quiz-btn"]').click();
    });
    await flush();

    expect(createMentorLiveQuiz).toHaveBeenCalledWith(
      expect.objectContaining({
        questionTimeSeconds: 15,
        durationMinutes: 4,
        lobbyMinutes: 15,
        answerReleaseMode: 'on_quiz_end',
      })
    );
  });
});
