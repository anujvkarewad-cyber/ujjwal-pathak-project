import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

jest.mock('react-router-dom', () => ({
  Link: ({ to, children, ...props }) => require('react').createElement('a', { href: to, ...props }, children),
  useParams: () => ({ id: 'UMP9001' }),
  useNavigate: () => jest.fn(),
}), { virtual: true });

jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

jest.mock('@/api/hooks', () => ({
  useStudent: jest.fn(),
  useStudentActivity: jest.fn(),
  useAddMentorNote: () => ({ isPending: false, mutate: jest.fn() }),
}));

jest.mock('@/api/studentAdmin', () => ({
  getAdminState: jest.fn().mockResolvedValue({ accessEnabled: true, removed: false }),
  setStudentAccess: jest.fn(),
  removeStudent: jest.fn(),
  restoreStudent: jest.fn(),
}));

jest.mock('@/components/charts/Charts', () => ({
  StudentWeeklyLine: () => require('react').createElement('div', { 'data-testid': 'weekly-chart' }),
  StudentMonthlyBar: () => require('react').createElement('div', { 'data-testid': 'monthly-chart' }),
  PerformanceRadar: () => require('react').createElement('div', { 'data-testid': 'radar-chart' }),
}));

jest.mock('@/components/students/profile/StudentTrackerHistory', () => () =>
  require('react').createElement('div', { 'data-testid': 'tracker-section' }));
jest.mock('@/components/students/profile/StudentTestsSummary', () => () =>
  require('react').createElement('div', { 'data-testid': 'tests-section' }));
jest.mock('@/components/students/profile/StudentSolvedSummary', () => () =>
  require('react').createElement('div', { 'data-testid': 'solved-section' }));

import { useStudent, useStudentActivity } from '@/api/hooks';
import { getAdminState } from '@/api/studentAdmin';
import StudentProfile from './StudentProfile';

global.IS_REACT_ACT_ENVIRONMENT = true;

test('student profile renders activity sections before charts and keeps access controls last', async () => {
  getAdminState.mockResolvedValue({ accessEnabled: true, removed: false });
  useStudent.mockReturnValue({
    isLoading: false,
    isError: false,
    data: {
      id: 'UMP9001',
      name: 'Profile Student',
      avatar: 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==',
      status: 'Active',
      risk: 'Low',
      level: 'Inter',
      batch: 'Fixture Batch',
      attempt: 'Jan 2027',
      email: 'student@example.test',
      phone: '',
      city: '',
      joinedOn: '2026-10-01',
      attendance: 90,
      studyHours: 5,
      submissionRate: 80,
      weekly: [],
      monthly: [],
      mentorNotes: [],
    },
  });
  useStudentActivity.mockReturnValue({
    data: { tests: {}, solved: {} },
    isLoading: false,
    isError: false,
    error: null,
    refetch: jest.fn(),
  });

  const host = document.createElement('div');
  document.body.appendChild(host);
  const root = createRoot(host);
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  try {
    await act(async () => root.render(
      <QueryClientProvider client={queryClient}>
        <StudentProfile />
      </QueryClientProvider>,
    ));
    const order = [
      'tracker-section',
      'tests-section',
      'solved-section',
      'weekly-chart',
      'monthly-chart',
      'access-removal-card',
    ].map((id) => host.querySelector(`[data-testid="${id}"]`));
    expect(order.every(Boolean)).toBe(true);
    const positions = order.map((node) => [...host.querySelectorAll('[data-testid]')].indexOf(node));
    expect(positions).toEqual([...positions].sort((a, b) => a - b));
    expect(host.textContent).not.toContain('Daily Tracker · Last 5 days');
  } finally {
    await act(async () => root.unmount());
    host.remove();
    queryClient.clear();
  }
});
