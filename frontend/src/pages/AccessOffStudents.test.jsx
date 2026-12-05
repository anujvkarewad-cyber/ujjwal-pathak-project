import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

jest.mock(
  'react-router-dom',
  () => ({
    Link: ({ to, children, ...props }) =>
      require('react').createElement('a', { href: to, ...props }, children),
  }),
  { virtual: true },
);

jest.mock('sonner', () => ({
  toast: { success: jest.fn(), error: jest.fn(), info: jest.fn() },
}));

const mockDownloadPdf = jest.fn().mockResolvedValue('UPM_Student_Access_History_Batch_Group_2026-11-30.pdf');
const mockSetStudentAccess = jest.fn().mockResolvedValue({ ok: true });

const mockCaptureSnapshot = jest.fn().mockResolvedValue({ ok: true });
const mockTurnOnAllAccess = jest.fn().mockResolvedValue({ ok: true, enabled: 1 });

jest.mock('@/api/studentAdmin', () => ({
  downloadAccessHistoryPdf: (...args) => mockDownloadPdf(...args),
  setStudentAccess: (...args) => mockSetStudentAccess(...args),
  captureAccessSnapshot: (...args) => mockCaptureSnapshot(...args),
  turnOnAllAccess: (...args) => mockTurnOnAllAccess(...args),
}));

jest.mock('@/api/hooks', () => ({
  useAccessOffStudents: jest.fn(),
  useAccessHistoryReport: jest.fn(),
  useAccessSnapshots: jest.fn(),
}));

import { useAccessHistoryReport, useAccessOffStudents, useAccessSnapshots } from '@/api/hooks';
import AccessOffStudents from './AccessOffStudents';

global.IS_REACT_ACT_ENVIRONMENT = true;

test('renders Batch-wise & Group-wise blocked students, repeat block badges, PDF download, and Turn ON action', async () => {
  // CRA's resetMocks:true clears module-scope mock implementations before the
  // test runs, so window.confirm gets a fresh always-approve implementation here.
  window.confirm = jest.fn(() => true);

  const currStudent = {
    id: 'UMP0101',
    studentId: 'UMP0101',
    name: 'Aarav Sharma',
    batch: 'Before Result Batch 1',
    group: 'Group 1',
    currentlyOff: true,
    wasBlockedBefore: true,
    previousBlocksCount: 2,
    timesBlocked: 3,
    currentBlockLabel: '2h',
    totalDaysBlocked: 5.4,
    totalDurationLabel: '5d 9h',
    accessReason: 'Daily tracker not submitted',
    lastReason: 'Daily tracker not submitted',
    rangeFrom: '2026-11-11',
    rangeTo: '2026-11-30',
    expectedDays: 8,
    submittedDays: 3,
    notSubmittedDays: 5,
    leaveDays: 1,
    absentDays: 1,
    recentTrackerDays: [
      { date: '2026-11-26', day: '26', dow: 'Thu', submitted: false, status: 'absent' },
      { date: '2026-11-27', day: '27', dow: 'Fri', submitted: false, status: 'leave' },
      { date: '2026-11-28', day: '28', dow: 'Sat', submitted: true, status: 'submitted' },
      { date: '2026-11-29', day: '29', dow: 'Sun', submitted: false, status: 'missed' },
      { date: '2026-11-30', day: '30', dow: 'Mon', submitted: false },
    ],
    intervals: [
      {
        index: 1,
        offAtShort: '12 Nov 26 09:00 AM',
        onAtShort: '16 Nov 26 05:00 AM',
        durationLabel: '3d 20h',
        reason: 'Missed tracker',
        active: false,
      },
      {
        index: 2,
        offAtShort: '23 Nov 26 09:00 AM',
        onAtShort: '24 Nov 26 09:00 PM',
        durationLabel: '1d 12h',
        reason: 'Skipped test',
        active: false,
      },
      {
        index: 3,
        offAtShort: '30 Nov 26 08:00 AM',
        onAtShort: 'STILL OFF',
        durationLabel: '2h',
        reason: 'Daily tracker not submitted',
        active: true,
      },
    ],
  };

  const prevStudent = {
    id: 'UMP0210',
    studentId: 'UMP0210',
    name: 'Neha Verma',
    batch: 'After Result Batch 1',
    group: 'Group 2',
    currentlyOff: false,
    wasBlockedBefore: true,
    previousBlocksCount: 1,
    timesBlocked: 1,
    currentBlockLabel: '-',
    totalDaysBlocked: 3.0,
    totalDurationLabel: '3d',
    accessReason: '',
    lastReason: 'No study log',
    intervals: [
      {
        index: 1,
        offAtShort: '26 Nov 26 09:00 AM',
        onAtShort: '29 Nov 26 09:00 AM',
        durationLabel: '3d',
        reason: 'No study log',
        active: false,
      },
    ],
  };

  useAccessOffStudents.mockReturnValue({
    isLoading: false,
    isError: false,
    refetch: jest.fn(),
    data: { students: [currStudent], count: 1 },
  });

  const snapDate = new Date(Date.now() - 2 * 86400000).toISOString().slice(0, 10);
  useAccessSnapshots.mockReturnValue({
    isLoading: false,
    data: {
      snapshots: [
        {
          date: snapDate,
          capturedAt: `${snapDate}T10:30:00.000Z`,
          count: 1,
          students: [
            {
              studentId: 'UMP0101',
              name: 'Aarav Sharma',
              batch: 'Before Result Batch 1',
              group: 'Group 1',
              reason: 'Daily tracker not submitted',
            },
          ],
        },
      ],
      count: 1,
    },
  });

  useAccessHistoryReport.mockReturnValue({
    isLoading: false,
    isError: false,
    refetch: jest.fn(),
    data: {
      currentlyOffStudents: [currStudent],
      previouslyOffStudents: [prevStudent],
      allEverBlockedStudents: [currStudent, prevStudent],
      batchGroupBreakdown: [
        {
          batch: 'Before Result Batch 1',
          group: 'Group 1',
          currentlyOffCount: 1,
          currentlyOffRepeatCount: 1,
          currentlyOffFirstTimeCount: 0,
          previouslyBlockedNowOnCount: 0,
          totalEverBlockedCount: 1,
          totalBlockIncidents: 3,
        },
      ],
    },
  });

  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);

  await act(async () => {
    root.render(
      <QueryClientProvider client={qc}>
        <AccessOffStudents />
      </QueryClientProvider>,
    );
  });

  expect(container.textContent).toContain('BATCH: Before Result Batch 1');
  expect(container.textContent).toContain('Before Result Batch 1 → Group 1 (1)');
  expect(container.textContent).toContain('Aarav Sharma');
  expect(container.textContent).toContain('YES — 2x Earlier');
  expect(container.textContent).toContain('3 times blocked');
  expect(container.textContent).toContain('Daily tracker not submitted');

  // Date-range filter (defaults to last 20 days, drives both queries)
  const rangeFrom = container.querySelector('[data-testid="access-range-from"]');
  const rangeTo = container.querySelector('[data-testid="access-range-to"]');
  expect(rangeFrom).not.toBeNull();
  expect(rangeTo).not.toBeNull();
  expect(rangeFrom.value).toMatch(/^\d{4}-\d{2}-\d{2}$/);
  expect(rangeTo.value).toMatch(/^\d{4}-\d{2}-\d{2}$/);
  expect(useAccessHistoryReport).toHaveBeenCalledWith(
    expect.objectContaining({ from: expect.any(String), to: expect.any(String) }),
  );

  // Not-submitted days in range, bounded by the join/tracker start
  expect(container.textContent).toContain('Not submitted:');
  expect(container.textContent).toContain('/8 days');
  const notSubmitted = container.querySelector('[data-testid="not-submitted-UMP0101"]');
  expect(notSubmitted).not.toBeNull();
  expect(notSubmitted.textContent).toContain('5');

  // Leave/absent days render as their own dots (L / A) and are called out
  // next to the not-submitted count as excused days.
  expect(container.querySelector('[title*="On leave (excused)"]')).not.toBeNull();
  expect(container.querySelector('[title*="Marked absent (excused)"]')).not.toBeNull();
  expect(container.querySelector('[title*="Not submitted"]')).not.toBeNull();
  const excused = container.querySelector('[data-testid="excused-UMP0101"]');
  expect(excused).not.toBeNull();
  expect(excused.textContent).toContain('L1');
  expect(excused.textContent).toContain('A1');

  // Click Download Full PDF button
  const pdfBtn = container.querySelector('[data-testid="download-access-history-pdf"]');
  expect(pdfBtn).not.toBeNull();
  await act(async () => {
    pdfBtn.click();
  });
  expect(mockDownloadPdf).toHaveBeenCalledWith({
    scope: 'all',
    batch: '',
    group: '',
  });

  // Click Turn ON button
  const turnOnBtn = container.querySelector('[data-testid="access-turn-on-UMP0101"]');
  expect(turnOnBtn).not.toBeNull();
  await act(async () => {
    turnOnBtn.click();
  });
  expect(mockSetStudentAccess).toHaveBeenCalledWith('UMP0101', true, '');

  // Bulk "ON ALL" button: one click restores every OFF student (confirm → API).
  const onAllBtn = container.querySelector('[data-testid="turn-on-all-access"]');
  expect(onAllBtn).not.toBeNull();
  expect(onAllBtn.textContent).toContain('ON ALL (1)');
  await act(async () => {
    onAllBtn.click();
  });
  expect(window.confirm).toHaveBeenCalled();
  expect(mockTurnOnAllAccess).toHaveBeenCalled();

  // Snapshot Log tab: saved "who was OFF" note renders + manual save works.
  const snapTabBtn = Array.from(container.querySelectorAll('button')).find((b) =>
    b.textContent.includes('Snapshot Log'),
  );
  expect(snapTabBtn).not.toBeNull();
  await act(async () => {
    snapTabBtn.click();
  });
  const snapLog = container.querySelector('[data-testid="access-snapshot-log"]');
  expect(snapLog).not.toBeNull();
  expect(snapLog.textContent).toContain('Aarav Sharma');
  expect(snapLog.textContent).toContain('UMP0101');
  expect(snapLog.textContent).toContain('saved');
  expect(snapLog.textContent).toContain('OFF');

  const saveBtn = container.querySelector('[data-testid="save-access-snapshot"]');
  expect(saveBtn).not.toBeNull();
  await act(async () => {
    saveBtn.click();
  });
  expect(mockCaptureSnapshot).toHaveBeenCalled();

  await act(async () => {
    root.unmount();
  });
  container.remove();
});
