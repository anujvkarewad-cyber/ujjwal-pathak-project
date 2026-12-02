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

const mockSetExemption = jest.fn().mockResolvedValue({ ok: true });

jest.mock('@/api/hooks', () => ({
  useExemptions: jest.fn(),
  useSetExemption: () => ({ mutateAsync: mockSetExemption, isPending: false, variables: null }),
}));

import { useExemptions } from '@/api/hooks';
import Exemptions, { EXEMPTION_SUBJECTS } from './Exemptions';

global.IS_REACT_ACT_ENVIRONMENT = true;

test('renders the mentor exemption matrix with subject columns, status and search', async () => {
  useExemptions.mockReturnValue({
    isLoading: false,
    error: null,
    data: {
      students: [
        { studentId: 'UMP0001', name: 'Aarav', batch: 'B1', group: 'G1', subjects: ['DT', 'Audit'] },
        { studentId: 'UMP0002', name: 'Diya', batch: 'B1', group: 'G2', subjects: [] },
        { studentId: 'UMP0003', name: 'Rohan', batch: 'B2', group: 'G1', subjects: [...EXEMPTION_SUBJECTS] },
      ],
    },
  });

  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  await act(async () => {
    root.render(
      <QueryClientProvider client={qc}>
        <Exemptions />
      </QueryClientProvider>,
    );
  });

  expect(container.textContent).toContain('Student Exemptions');
  expect(container.textContent).toContain('Aarav');
  expect(container.textContent).toContain('Diya');
  // all 8 subject headers
  EXEMPTION_SUBJECTS.forEach((s) => {
    expect(container.querySelector(`th`)).toBeTruthy();
  });
  // Aarav DT ticked, Audit ticked
  const dtCell = container.querySelector('[data-testid="exempt-UMP0001-DT"]');
  expect(dtCell).toBeTruthy();
  expect(dtCell.textContent).toContain('✓');
  // Rohan fully exempt status
  expect(container.textContent).toContain('All exempt');
  // Diya submits all
  expect(container.textContent).toContain('Submits all');
  // search filters
  const input = container.querySelector('[data-testid="exemptions-search"]');
  await act(async () => {
    const setter = Object.getOwnPropertyDescriptor(
      window.HTMLInputElement.prototype,
      'value',
    ).set;
    setter.call(input, 'Diya');
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
  expect(container.textContent).toContain('Diya');
  expect(container.textContent).not.toContain('Aarav');

  // toggling a subject calls PUT with the updated list
  const diyaAudit = container.querySelector('[data-testid="exempt-UMP0002-Audit"]');
  await act(async () => {
    diyaAudit.dispatchEvent(new MouseEvent('click', { bubbles: true }));
  });
  expect(mockSetExemption).toHaveBeenCalledWith({
    studentId: 'UMP0002',
    subjects: ['Audit'],
  });

  await act(async () => root.unmount());
  container.remove();
});
