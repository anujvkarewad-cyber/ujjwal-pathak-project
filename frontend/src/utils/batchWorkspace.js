import { normalizeStudentGroup } from './studentGroup';

export const WORKSPACE_GROUPS = [
  { key: 'group1', label: 'Group 1', trackerLabel: 'Group 1' },
  { key: 'group2', label: 'Group 2', trackerLabel: 'Group 2' },
  { key: 'both', label: 'Both', trackerLabel: 'Both Groups' },
];

// Only populated, current-roster batches. Never seed planned/demo batches.
export function currentBatchNames(students = []) {
  return [...new Set(students.map(s => String(s.batch || '').trim()).filter(Boolean))]
    .sort((a, b) => a.localeCompare(b, 'en', { sensitivity: 'base' }));
}
export function workspaceStudents(students = [], batch, groupKey) {
  const batches = (Array.isArray(batch) ? batch : [batch]).filter(Boolean);
  const groups = (Array.isArray(groupKey) ? groupKey : [groupKey]).filter(key => WORKSPACE_GROUPS.some(g => g.key === key));
  if (!batches.length || !groups.length) return [];
  const batchSet = new Set(batches);
  const groupSet = new Set(groups);
  return students.filter(s => batchSet.has(String(s.batch || '').trim()) && groupSet.has(normalizeStudentGroup(s.group)));
}
