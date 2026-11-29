export const ENROLLMENT_BATCHES = [
  'Before Result Batch 1',
  'Before Result Batch 2',
  'After Result Batch 1',
  'After Result Batch 1 With Classes',
  'After Result Batch 2',
  'Last 25 days planner batch',
];

export const ALL_BATCHES = 'All Batches';

export const EXCLUDED_NOTES_BATCHES = ['super 30', 'workbook review'];

export function isExcludedNotesBatch(batchName) {
  const norm = String(batchName || '').trim().toLowerCase();
  if (!norm) return true;
  if (norm === 'all' || norm === 'all batches' || norm === 'unassigned') return true;
  return EXCLUDED_NOTES_BATCHES.includes(norm);
}
