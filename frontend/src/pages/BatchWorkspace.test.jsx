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

async function selectValue(select, value) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(select, value);
    select.dispatchEvent(new Event('change', { bubbles: true }));
  });
}

test('workspace uses single-cohort controls instead of top-level multi-select checkboxes', async () => {
  const host = document.createElement('div');
  document.body.appendChild(host);
  const root = createRoot(host);
  try {
    await act(async () => root.render(<BatchWorkspace />));
    expect([...host.querySelectorAll('[data-testid="selected-roster"] li')].map(item => item.textContent)).toEqual(['A1 Student']);
    expect(host.querySelectorAll('input[type="checkbox"]')).toHaveLength(0);

    await selectValue(host.querySelector('select[aria-label="Workspace batch"]'), 'Batch B');
    expect([...host.querySelectorAll('[data-testid="selected-roster"] li')].map(item => item.textContent)).toEqual(['B1 Student']);

    await act(async () => host.querySelector('button:not([aria-pressed="true"])').click());
    expect([...host.querySelectorAll('[data-testid="selected-roster"] li')].map(item => item.textContent)).toEqual(['B2 Student']);
    expect(host.textContent).toContain('1 current students · Exclusive membership');
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});
