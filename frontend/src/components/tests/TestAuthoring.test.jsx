import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import TestAuthoring from './TestAuthoring';
import {
  createMentorTest,
  listMentorTests,
  updateMentorTest,
} from '@/api/mentorTestsAdmin';

jest.mock('@/api/mentorTestsAdmin', () => ({
  createMentorTest: jest.fn(),
  deleteMentorTest: jest.fn(),
  formatBytes: jest.fn((bytes) => `${bytes} bytes`),
  listMentorTests: jest.fn(),
  setMentorTestPublished: jest.fn(),
  updateMentorTest: jest.fn(),
  uploadTestFile: jest.fn(),
}));

global.IS_REACT_ACT_ENVIRONMENT = true;

let host;
let root;
const COST_CHAPTER = 'Ch 1 — Introduction to Cost and Management Accounting';
const ACCOUNT_CHAPTER = 'Ch 1 — Introduction to Accounting Standards';

beforeEach(() => {
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
  listMentorTests.mockReset().mockResolvedValue({ items: [] });
  createMentorTest.mockReset().mockResolvedValue({ test: { title: `Practice test — ${COST_CHAPTER}` } });
  updateMentorTest.mockReset().mockResolvedValue({ ok: true });
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

async function renderAuthoring() {
  await act(async () => {
    root.render(<TestAuthoring />);
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

async function click(element) {
  await act(async () => element.click());
}

async function changeSelect(element, value) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(element, value);
    element.dispatchEvent(new Event('change', { bubbles: true }));
  });
}

function chapterCheckbox(chapter) {
  const inputs = [...host.querySelectorAll('input[type="checkbox"][data-testid^="test-chapter-"]')];
  return inputs.find((input) => input.getAttribute('data-testid') === `test-chapter-${chapter}`) || null;
}

test('the test name is optional while at least one subject chapter is required', async () => {
  await renderAuthoring();
  await click(host.querySelector('[data-testid="create-test"]'));

  const title = host.querySelector('[data-testid="test-title"]');
  expect(title).not.toBeNull();
  expect(title.required).toBe(false);
  expect(host.textContent).toContain('Optional. Leave blank');
  expect(host.querySelector('[data-testid="test-chapter-group"]').getAttribute('aria-required')).toBe('true');
  expect(chapterCheckbox(COST_CHAPTER)).not.toBeNull();
  expect(chapterCheckbox(ACCOUNT_CHAPTER)).toBeNull();

  await click(host.querySelector('[data-testid="save-test"]'));
  expect(host.querySelector('[role="alert"]').textContent).toContain('Choose at least one chapter');
  expect(createMentorTest).not.toHaveBeenCalled();
});

test('selecting Both targets the dedicated Both cohort only', async () => {
  await renderAuthoring();
  await click(host.querySelector('[data-testid="create-test"]'));
  await click(chapterCheckbox(COST_CHAPTER));
  const both = [...host.querySelectorAll('[data-testid="test-group"] input[type="checkbox"]')]
    .find((input) => input.parentElement.textContent.trim() === 'Both');
  expect(both).not.toBeNull();
  await click(both);
  await click(host.querySelector('[data-testid="save-test"]'));

  expect(createMentorTest).toHaveBeenCalledWith(expect.objectContaining({
    groups: ['Both'],
    group: 'Both',
  }));
});

test('changing the subject filters its chapters and clears the previous selection', async () => {
  await renderAuthoring();
  await click(host.querySelector('[data-testid="create-test"]'));
  await click(chapterCheckbox(COST_CHAPTER));
  expect(chapterCheckbox(COST_CHAPTER).checked).toBe(true);
  expect(host.textContent).toContain(`Materials under Costing → ${COST_CHAPTER}`);

  await changeSelect(host.querySelector('[data-testid="test-subject"]'), 'Accounts');
  expect(chapterCheckbox(COST_CHAPTER)).toBeNull();
  expect(chapterCheckbox(ACCOUNT_CHAPTER)).not.toBeNull();
  expect(chapterCheckbox(ACCOUNT_CHAPTER).checked).toBe(false);
  expect(host.textContent).toContain('Choose at least one chapter for this subject');
});

test('saving with a blank manual name stores the selected chapter and derives a test title', async () => {
  await renderAuthoring();
  await click(host.querySelector('[data-testid="create-test"]'));
  await click(chapterCheckbox(COST_CHAPTER));
  await click(host.querySelector('[data-testid="save-test"]'));

  expect(createMentorTest).toHaveBeenCalledTimes(1);
  expect(createMentorTest.mock.calls[0][0]).toEqual(expect.objectContaining({
    title: '',
    subject: 'Costing',
    chapters: [COST_CHAPTER],
  }));
  expect(host.textContent).toContain(`Practice test — ${COST_CHAPTER}`);
});

test('batch and group audiences use checkboxes and save multiple selections', async () => {
  await renderAuthoring();
  await click(host.querySelector('[data-testid="create-test"]'));

  const batchChecks = [...host.querySelectorAll('[data-testid="test-batch"] input[type="checkbox"]')];
  const groupChecks = [...host.querySelectorAll('[data-testid="test-group"] input[type="checkbox"]')];
  expect(host.querySelector('[data-testid="test-batch"] select')).toBeNull();
  expect(host.querySelector('[data-testid="test-group"] select')).toBeNull();
  expect(batchChecks.length).toBeGreaterThan(2);
  expect(groupChecks.map((input) => input.parentElement.textContent.trim())).toEqual(['All Groups', 'Group 1', 'Group 2', 'Both']);

  await click(chapterCheckbox(COST_CHAPTER));
  await click(batchChecks[1]);
  await click(batchChecks[2]);
  await click(groupChecks[1]);
  await click(groupChecks[2]);
  await click(host.querySelector('[data-testid="save-test"]'));

  expect(createMentorTest).toHaveBeenCalledWith(expect.objectContaining({
    batches: expect.arrayContaining([batchChecks[1].parentElement.textContent.trim(), batchChecks[2].parentElement.textContent.trim()]),
    groups: ['Group 1', 'Group 2'],
    group: 'All Groups',
  }));
});

test('selecting Group 1 alone saves only Group 1', async () => {
  await renderAuthoring();
  await click(host.querySelector('[data-testid="create-test"]'));
  await click(chapterCheckbox(COST_CHAPTER));
  const groupOne = [...host.querySelectorAll('[data-testid="test-group"] input[type="checkbox"]')]
    .find((input) => input.parentElement.textContent.trim() === 'Group 1');
  await click(groupOne);
  await click(host.querySelector('[data-testid="save-test"]'));

  expect(createMentorTest).toHaveBeenCalledWith(expect.objectContaining({
    groups: ['Group 1'],
    group: 'Group 1',
  }));
});

test('editing a legacy exclusive-group test allows multi-group save and clears exclusivity', async () => {
  listMentorTests.mockResolvedValue({ items: [{
    testId: 'MT-OLD',
    title: 'Old scoped test',
    kind: 'paper-test',
    subject: 'Costing',
    chapters: [COST_CHAPTER],
    batch: 'Before Result Batch 1',
    batches: ['Before Result Batch 1'],
    group: 'Group 1',
    groups: ['Group 1'],
    exclusiveGroup: true,
    published: false,
  }] });
  await renderAuthoring();
  await click(host.querySelector('[data-testid="edit-test-MT-OLD"]'));
  const groupTwo = [...host.querySelectorAll('[data-testid="test-group"] input[type="checkbox"]')]
    .find((input) => input.parentElement.textContent.trim() === 'Group 2');
  await click(groupTwo);
  await click(host.querySelector('[data-testid="save-test"]'));

  expect(updateMentorTest).toHaveBeenCalledWith('MT-OLD', expect.objectContaining({
    groups: ['Group 1', 'Group 2'],
    exclusiveGroup: false,
  }));
  expect(host.querySelector('[role="alert"]')).toBeNull();
});
