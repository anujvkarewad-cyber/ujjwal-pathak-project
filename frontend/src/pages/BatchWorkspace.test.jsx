import React, { act } from 'react';
import { createRoot } from 'react-dom/client';

jest.mock('@tanstack/react-query', () => ({
  useQuery: ({ queryKey }) => queryKey[0] === 'workspace-roster'
    ? { data: { students: [
      { id: 'A1', name: 'A1 Student', batch: 'Batch A', group: 'Group 1' },
      { id: 'A2', name: 'A2 Student', batch: 'Batch A', group: 'Group 2' },
      { id: 'B1', name: 'B1 Student', batch: 'Batch B', group: 'Group 1' },
      { id: 'B2', name: 'B2 Student', batch: 'Batch B', group: 'Group 2' },
    ] }, isLoading: false, error: null, refetch: jest.fn() }
    : { data: null, isFetching: false, error: null, refetch: jest.fn() },
}));
jest.mock('react-router-dom', () => ({
  Link: ({ to, children }) => <a href={to}>{children}</a>,
  useSearchParams: () => [new URLSearchParams()],
}), { virtual: true });
jest.mock('@/api/tracker', () => ({ getMissedTrackerReport: jest.fn() }));
jest.mock('@/api/mentorWorkspace', () => ({ getWorkspaceRoster: jest.fn() }));
jest.mock('@/components/students/WorkspaceActions', () => () => null);
jest.mock('@/pages/Tests', () => () => null);
jest.mock('@/pages/Notes', () => () => null);
jest.mock('@/pages/Messages', () => () => null);
jest.mock('@/pages/PasswordReset', () => () => null);
jest.mock('@/components/tracker/MissedTrackerReport', () => () => null);
jest.mock('@/pages/DailyTracker', () => () => null);
jest.mock('@/pages/SolvedQuestions', () => () => null);
jest.mock('@/pages/Leaderboard', () => () => null);
jest.mock('@/components/students/StudentTable', () => ({ providedStudents = [] }) => (
  <ul data-testid="selected-roster">{providedStudents.map(student => <li key={student.id}>{student.name}</li>)}</ul>
));

import BatchWorkspace from './BatchWorkspace';

global.IS_REACT_ACT_ENVIRONMENT = true;

test('batch and group checkboxes combine multiple cohorts and filter roster rows', async () => {
  const host = document.createElement('div');
  document.body.appendChild(host);
  const root = createRoot(host);
  try {
    await act(async () => root.render(<BatchWorkspace />));
    expect([...host.querySelectorAll('[data-testid="selected-roster"] li')].map(item => item.textContent)).toEqual(['A1 Student']);

    await act(async () => host.querySelector('input[aria-label="Batch Batch B"]').click());
    expect([...host.querySelectorAll('[data-testid="selected-roster"] li')].map(item => item.textContent)).toEqual(['A1 Student', 'B1 Student']);

    await act(async () => host.querySelector('input[aria-label="Group Group 2"]').click());
    expect([...host.querySelectorAll('[data-testid="selected-roster"] li')].map(item => item.textContent)).toEqual(['A1 Student', 'A2 Student', 'B1 Student', 'B2 Student']);
    expect(host.textContent).toContain('4 selected cohorts · 4 current students');
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});
