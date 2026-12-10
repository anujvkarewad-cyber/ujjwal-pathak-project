import jsPDF from 'jspdf';
import autoTable from 'jspdf-autotable';
import { SOLVED_QUESTION_SUBJECTS, resolveMentorProofUrl } from '@/api/tracker';

const SUBJECT_COLUMNS = [
  ['Accounts', 'Acc'],
  ['Law', 'Law'],
  ['DT', 'DT'],
  ['GST', 'GST'],
  ['Costing', 'Cost'],
  ['Audit', 'Audit'],
  ['FM', 'FM'],
  ['SM', 'SM'],
];

const GROUP_1_SUBJECTS = ['Accounts', 'Law', 'DT', 'GST'];
const GROUP_2_SUBJECTS = ['Costing', 'Audit', 'FM', 'SM'];

const STATUS_STYLES = {
  Submitted: { fill: [220, 252, 231], text: [21, 128, 61] },
  'Not Submitted': { fill: [255, 228, 230], text: [190, 18, 60] },
  'Other Subject': { fill: [254, 243, 199], text: [146, 64, 14] },
  'On Leave': { fill: [219, 234, 254], text: [29, 78, 216] },
  Absent: { fill: [254, 243, 199], text: [146, 64, 14] },
  Exempt: { fill: [237, 233, 254], text: [109, 40, 217] },
  'Not Expected': { fill: [241, 245, 249], text: [100, 116, 139] },
};

const STATUS_LABELS = {
  submitted: 'Submitted',
  not_submitted: 'Not Submitted',
  logged_other: 'Other Subject',
  leave: 'On Leave',
  absent: 'Absent',
  exempt: 'Exempt',
  not_expected: 'Not Expected',
};

const STATUS_RANK = {
  not_submitted: 0,
  logged_other: 1,
  exempt: 2,
  leave: 3,
  absent: 4,
  submitted: 5,
  not_expected: 6,
};

const STATUS_FILTER_LABELS = {
  all: 'All statuses',
  submitted: 'Submitted',
  not_submitted: 'Pending / Not Submitted',
  excused: 'Excused / Exempt',
};

const SUBJECT_CODE_STYLES = {
  S: { fill: [220, 252, 231], text: [21, 128, 61] },
  P: { fill: [255, 228, 230], text: [190, 18, 60] },
  E: { fill: [237, 233, 254], text: [109, 40, 217] },
  '-': { fill: [241, 245, 249], text: [148, 163, 184] },
};

function applicableSubjectsFor(row, subjects) {
  if (Array.isArray(row.applicableSubjects)) return row.applicableSubjects;
  const group = String(row.group || '').trim().toLowerCase();
  if (group.includes('both')) return subjects;
  if (/\bgroup\s*1\b|\bg1\b/.test(group)) {
    return GROUP_1_SUBJECTS.filter((subject) => subjects.includes(subject));
  }
  if (/\bgroup\s*2\b|\bg2\b/.test(group)) {
    return GROUP_2_SUBJECTS.filter((subject) => subjects.includes(subject));
  }
  return subjects;
}

function subjectCode(row, subject, subjects) {
  if (!applicableSubjectsFor(row, subjects).includes(subject)) return '-';
  if ((row.exemptSubjects || []).includes(subject)) return 'E';
  const count = Number(row.bySubject?.[subject] || 0);
  if (count > 0 || submittedSubjectsFor(row, subjects).includes(subject)) return 'S';
  return 'P';
}

function pendingSubjectsFor(row, subjects) {
  if (Array.isArray(row.pendingSubjects)) return row.pendingSubjects;
  const exempt = new Set(row.exemptSubjects || []);
  const submitted = new Set(submittedSubjectsFor(row, subjects));
  return applicableSubjectsFor(row, subjects).filter(
    (subject) => (
      !exempt.has(subject)
      && !submitted.has(subject)
      && !(Number(row.bySubject?.[subject] || 0) > 0)
    ),
  );
}

function submittedSubjectsFor(row, subjects) {
  if (Array.isArray(row.submittedSubjects)) return row.submittedSubjects;
  const sheetSubjects = new Set(
    (row.sheets || []).map((sheet) => sheet?.subject).filter(Boolean),
  );
  return applicableSubjectsFor(row, subjects).filter(
    (subject) => sheetSubjects.has(subject) || Number(row.bySubject?.[subject] || 0) > 0,
  );
}

function submittedWorkFor(row, subjects) {
  const grouped = new Map();
  (row.sheets || []).forEach((sheet) => {
    if (!sheet?.subject && !sheet?.sheetName && !sheet?.chapterName && !sheet?.notes) return;
    const subject = String(sheet.subject || 'Other');
    if (!grouped.has(subject)) {
      grouped.set(subject, { titles: [], count: 0, sheets: 0, dates: [] });
    }
    const detail = grouped.get(subject);
    const title = sheet.sheetName
      || sheet.chapterName
      || sheet.notes
      || (sheet.subject === 'Daily Proof' ? 'Daily Sheet' : 'Practice sheet');
    if (!detail.titles.includes(title)) detail.titles.push(title);
    detail.count += Number(sheet.count || 0);
    detail.sheets += 1;
    if (sheet.date && !detail.dates.includes(sheet.date)) detail.dates.push(sheet.date);
  });

  const lines = [...grouped.entries()].map(([subject, detail]) => {
    const titles = detail.titles.join('; ');
    const quantity = detail.count > 0
      ? `${detail.count} Qs`
      : `${detail.sheets} sheet${detail.sheets === 1 ? '' : 's'}`;
    const date = detail.dates.length === 1 ? `, ${displayDate(detail.dates[0])}` : '';
    return `${subject} — ${titles} (${quantity}${date})`;
  });

  submittedSubjectsFor(row, subjects).forEach((subject) => {
    if (grouped.has(subject)) return;
    const count = Number(row.bySubject?.[subject] || 0);
    lines.push(`${subject} — ${count > 0 ? `${count} Qs` : 'Submitted'}`);
  });
  return lines;
}

function pendingDetailsFor(row, subjects, chapterName, subject) {
  const pending = pendingSubjectsFor(row, subjects);
  if (!pending.length) return 'None';
  if (!chapterName) return pending.join(', ');
  return pending
    .map((item) => (
      item === subject || pending.length === 1 ? `${item} — ${chapterName}` : item
    ))
    .join(', ');
}

function exemptionLabel(row) {
  if (row.exemptionStatus) return row.exemptionStatus;
  if (row.status === 'exempt') return 'Fully exempt';
  return (row.exemptSubjects || []).length ? 'Partially exempt' : 'Not exempt';
}

function proofUrlFor(sheet) {
  return resolveMentorProofUrl(sheet?.mentorProofUrl || sheet?.proofUrl);
}

function sheetCountFor(row) {
  return (row.sheets || []).filter((sheet) => Boolean(proofUrlFor(sheet))).length;
}

function sheetDetailsFor(rows) {
  return rows.flatMap((row) => (row.sheets || [])
    .filter((sheet) => (
      sheet.sheetName
      || sheet.chapterName
      || sheet.notes
      || sheet.count
      || proofUrlFor(sheet)
    ))
    .map((sheet) => ({
      studentName: row.studentName || '-',
      studentId: row.studentId || '-',
      date: sheet.date || '-',
      subject: sheet.subject || '-',
      count: sheet.count ?? '',
      sheetName: sheet.sheetName
        || sheet.chapterName
        || sheet.notes
        || (sheet.subject === 'Daily Proof' ? 'Daily Sheet' : '-'),
      proofUrl: proofUrlFor(sheet),
    })));
}

function displayDate(value) {
  if (!value) return '-';
  const parsed = new Date(`${String(value).slice(0, 10)}T12:00:00`);
  if (Number.isNaN(parsed.getTime())) return String(value);
  return parsed.toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' });
}

function statusLabel(row) {
  return STATUS_LABELS[row.status] || row.status || '-';
}

function sortRows(rows) {
  return [...rows].sort((a, b) => {
    const batch = String(a.batch || '').localeCompare(String(b.batch || ''), 'en', { sensitivity: 'base' });
    if (batch) return batch;
    const group = String(a.group || '').localeCompare(String(b.group || ''), 'en', { sensitivity: 'base' });
    if (group) return group;
    const rank = (STATUS_RANK[a.status] ?? 9) - (STATUS_RANK[b.status] ?? 9);
    if (rank) return rank;
    return String(a.studentName || '').localeCompare(String(b.studentName || ''), 'en', { sensitivity: 'base' });
  });
}

function drawSummaryCard(doc, { x, y, width, label, value, color }) {
  doc.setFillColor(248, 250, 252);
  doc.setDrawColor(226, 232, 240);
  doc.roundedRect(x, y, width, 20, 2, 2, 'FD');
  doc.setTextColor(100, 116, 139);
  doc.setFont('helvetica', 'bold');
  doc.setFontSize(6.8);
  doc.text(label.toUpperCase(), x + 3, y + 6);
  doc.setTextColor(...color);
  doc.setFontSize(16);
  doc.text(String(value), x + 3, y + 15);
}

function drawFirstPageHeader(doc, options, summary) {
  const pageWidth = doc.internal.pageSize.getWidth();
  const margin = 10;
  doc.setFillColor(15, 23, 42);
  doc.rect(0, 0, pageWidth, 34, 'F');
  doc.setFillColor(37, 99, 235);
  doc.rect(0, 32, pageWidth, 2, 'F');

  doc.setTextColor(255, 255, 255);
  doc.setFont('helvetica', 'bold');
  doc.setFontSize(15);
  doc.text('Ujjwal Pathak Mentorship', margin, 11);
  doc.setFontSize(11);
  doc.text('Solved Questions - Subject-wise Submission Report', margin, 18);
  doc.setFont('helvetica', 'normal');
  doc.setFontSize(6.6);
  const filterLine = [
    `Period: ${displayDate(options.fromDate)} to ${displayDate(options.toDate)}`,
    `Batch: ${options.batch || 'All Batches'}`,
    `Group: ${options.group || 'All Groups'}`,
    `Subject: ${options.subject || 'All Subjects'}`,
    options.chapterName ? `Chapter: ${options.chapterName}` : '',
    `Status: ${STATUS_FILTER_LABELS[options.statusFilter] || options.statusFilter || 'All statuses'}`,
    options.search ? `Search: ${options.search}` : '',
  ].filter(Boolean).join('  |  ');
  doc.text(doc.splitTextToSize(filterLine, pageWidth - margin * 2), margin, 25);

  const gap = 3;
  const cardWidth = (pageWidth - margin * 2 - gap * 5) / 6;
  const cards = [
    { label: 'Students', value: summary.total, color: [37, 99, 235] },
    { label: 'Submitted', value: summary.submitted, color: [21, 128, 61] },
    { label: 'Pending', value: summary.pending, color: [190, 18, 60] },
    { label: 'Fully exempt', value: summary.exempt, color: [109, 40, 217] },
    { label: 'Questions solved', value: summary.questions, color: [8, 145, 178] },
    { label: 'Sheets uploaded', value: summary.sheets, color: [124, 58, 237] },
  ];
  cards.forEach((card, index) => drawSummaryCard(doc, {
    x: margin + index * (cardWidth + gap),
    y: 38,
    width: cardWidth,
    ...card,
  }));

  doc.setFont('helvetica', 'normal');
  doc.setFontSize(7);
  doc.setTextColor(71, 85, 105);
  doc.text('Legend:  S = Submitted    P = Pending / Not Submitted    E = Exempt    - = Not applicable', margin, 64);
  doc.setTextColor(100, 116, 139);
  doc.text('Fully exempt students are excluded from pending/defaulters counts. Partial exemptions are shown per student.', margin, 68);
}

function drawCompactPageHeader(doc, options) {
  const pageWidth = doc.internal.pageSize.getWidth();
  doc.setFillColor(15, 23, 42);
  doc.rect(0, 0, pageWidth, 11, 'F');
  doc.setTextColor(255, 255, 255);
  doc.setFont('helvetica', 'bold');
  doc.setFontSize(7.5);
  doc.text('Ujjwal Pathak Mentorship - Solved Questions Report', 10, 7);
  doc.setFont('helvetica', 'normal');
  doc.setFontSize(6.5);
  doc.text(`${displayDate(options.fromDate)} to ${displayDate(options.toDate)}`, pageWidth - 10, 7, { align: 'right' });
}

export function downloadSolvedQuestionsPdf(rows, options = {}) {
  const {
    fromDate,
    toDate,
    batch = 'All Batches',
    group = 'All Groups',
    subject = 'All Subjects',
    chapterName = '',
    statusFilter = 'all',
    search = '',
    subjects = SOLVED_QUESTION_SUBJECTS,
  } = options;
  const sortedRows = sortRows(rows || []);
  const sheetDetails = sheetDetailsFor(sortedRows);
  const summary = {
    total: sortedRows.length,
    submitted: sortedRows.filter((row) => row.status === 'submitted').length,
    pending: sortedRows.filter((row) => ['not_submitted', 'logged_other'].includes(row.status)).length,
    exempt: sortedRows.filter((row) => row.status === 'exempt').length,
    questions: sortedRows.reduce((sum, row) => sum + Number(row.totalSolved || 0), 0),
    sheets: sheetDetails.filter((sheet) => Boolean(sheet.proofUrl)).length,
  };
  const headerOptions = {
    fromDate,
    toDate,
    batch,
    group,
    subject,
    chapterName,
    statusFilter,
    search: String(search || '').trim(),
  };

  const doc = new jsPDF({ orientation: 'landscape', unit: 'mm', format: 'a4' });
  doc.setProperties({
    title: 'Solved Questions - Subject-wise Submission Report',
    subject: `${displayDate(fromDate)} to ${displayDate(toDate)}`,
    author: 'Ujjwal Pathak Mentorship',
    creator: 'Ujjwal Pathak Mentor Dashboard',
  });
  drawFirstPageHeader(doc, headerOptions, summary);

  if (!sortedRows.length) {
    doc.setTextColor(100, 116, 139);
    doc.setFont('helvetica', 'normal');
    doc.setFontSize(10);
    doc.text('No students match the selected filters.', 12, 84);
  } else {
    autoTable(doc, {
      startY: 74,
      margin: { top: 16, right: 10, bottom: 14, left: 10 },
      head: [[
        '#',
        'Student',
        'Student ID',
        'Batch / Group',
        'Status / exemption',
        ...SUBJECT_COLUMNS.map(([, label]) => label),
        'Submitted subjects',
        'Pending subjects',
        'Exempt subjects',
        'Qs',
        'Sheets',
      ]],
      body: sortedRows.map((row, index) => [
        index + 1,
        row.studentName || '-',
        row.studentId || '-',
        `${row.batch || '-'}\n${row.group || '-'}`,
        `${statusLabel(row)}\n${exemptionLabel(row)}`,
        ...SUBJECT_COLUMNS.map(([key]) => subjectCode(row, key, subjects)),
        submittedSubjectsFor(row, subjects).join(', ') || '-',
        pendingSubjectsFor(row, subjects).join(', ') || '-',
        (row.exemptSubjects || []).join(', ') || '-',
        row.totalSolved ?? 0,
        sheetCountFor(row),
      ]),
      theme: 'grid',
      styles: {
        font: 'helvetica',
        fontSize: 6.4,
        cellPadding: 1.05,
        valign: 'middle',
        overflow: 'linebreak',
        lineColor: [226, 232, 240],
        lineWidth: 0.15,
      },
      headStyles: {
        fillColor: [30, 64, 175],
        textColor: 255,
        fontStyle: 'bold',
        fontSize: 6.3,
        halign: 'center',
        valign: 'middle',
        cellPadding: 1.3,
      },
      alternateRowStyles: { fillColor: [248, 250, 252] },
      columnStyles: {
        0: { cellWidth: 6, halign: 'center', textColor: [100, 116, 139] },
        1: { cellWidth: 34, halign: 'left', fontStyle: 'bold' },
        2: { cellWidth: 17, halign: 'left' },
        3: { cellWidth: 26, halign: 'left', fontSize: 5.9 },
        4: { cellWidth: 26, halign: 'left', fontStyle: 'bold', fontSize: 5.9 },
        5: { cellWidth: 7, halign: 'center' },
        6: { cellWidth: 7, halign: 'center' },
        7: { cellWidth: 7, halign: 'center' },
        8: { cellWidth: 7, halign: 'center' },
        9: { cellWidth: 7, halign: 'center' },
        10: { cellWidth: 7, halign: 'center' },
        11: { cellWidth: 7, halign: 'center' },
        12: { cellWidth: 7, halign: 'center' },
        13: { cellWidth: 34, halign: 'left', fontSize: 5.9 },
        14: { cellWidth: 34, halign: 'left', fontSize: 5.9 },
        15: { cellWidth: 24, halign: 'left', fontSize: 5.9 },
        16: { cellWidth: 11, halign: 'center', fontStyle: 'bold' },
        17: { cellWidth: 9, halign: 'center' },
      },
      rowPageBreak: 'avoid',
      willDrawPage: (hook) => {
        if (hook.pageNumber > 1) drawCompactPageHeader(doc, headerOptions);
      },
      didParseCell: (hook) => {
        if (hook.section !== 'body') return;
        const column = hook.column.index;
        if (column === 4) {
          const style = STATUS_STYLES[String(hook.cell.raw).split('\n')[0]];
          if (style) {
            hook.cell.styles.fillColor = style.fill;
            hook.cell.styles.textColor = style.text;
          }
          return;
        }
        if (column >= 5 && column <= 12) {
          const style = SUBJECT_CODE_STYLES[hook.cell.raw] || SUBJECT_CODE_STYLES['-'];
          hook.cell.styles.fillColor = style.fill;
          hook.cell.styles.textColor = style.text;
          hook.cell.styles.fontStyle = 'bold';
          hook.cell.styles.halign = 'center';
          return;
        }
        if (column === 13 && hook.cell.raw !== '-') {
          hook.cell.styles.fillColor = [240, 253, 244];
          hook.cell.styles.textColor = [21, 128, 61];
        }
        if (column === 14 && hook.cell.raw !== '-') {
          hook.cell.styles.fillColor = [255, 241, 242];
          hook.cell.styles.textColor = [190, 18, 60];
        }
        if (column === 15 && hook.cell.raw !== '-') {
          hook.cell.styles.fillColor = [245, 243, 255];
          hook.cell.styles.textColor = [109, 40, 217];
        }
      },
    });
  }

  if (sortedRows.length) {
    doc.addPage();
    doc.setFont('helvetica', 'bold');
    doc.setFontSize(11);
    doc.setTextColor(15, 23, 42);
    doc.text('Student-wise Submission Details', 10, 18);
    doc.setFont('helvetica', 'normal');
    doc.setFontSize(7);
    doc.setTextColor(100, 116, 139);
    doc.text('Submitted work lists the exact sheet/chapter and questions. Pending shows what is still not submitted.', 10, 23);

    autoTable(doc, {
      startY: 27,
      margin: { top: 16, right: 10, bottom: 14, left: 10 },
      head: [[
        '#',
        'Student / ID',
        'Status / exemption',
        'Submitted work (subject - sheet/chapter - Qs)',
        'Pending / not submitted',
        'Exempt subjects',
      ]],
      body: sortedRows.map((row, index) => [
        index + 1,
        `${row.studentName || '-'}\n${row.studentId || '-'}`,
        `${statusLabel(row)}\n${exemptionLabel(row)}`,
        submittedWorkFor(row, subjects).join('\n') || 'No submission in selected period',
        pendingDetailsFor(row, subjects, chapterName, subject),
        (row.exemptSubjects || []).join(', ') || '-',
      ]),
      theme: 'grid',
      styles: {
        font: 'helvetica',
        fontSize: 7,
        cellPadding: 1.2,
        valign: 'top',
        overflow: 'linebreak',
        lineColor: [226, 232, 240],
        lineWidth: 0.15,
      },
      headStyles: {
        fillColor: [30, 64, 175],
        textColor: 255,
        fontStyle: 'bold',
        fontSize: 7,
        halign: 'center',
        valign: 'middle',
        cellPadding: 1.4,
      },
      alternateRowStyles: { fillColor: [248, 250, 252] },
      columnStyles: {
        0: { cellWidth: 7, halign: 'center', textColor: [100, 116, 139] },
        1: { cellWidth: 44, halign: 'left', fontStyle: 'bold' },
        2: { cellWidth: 30, halign: 'left', fontStyle: 'bold' },
        3: { cellWidth: 98, halign: 'left' },
        4: { cellWidth: 62, halign: 'left' },
        5: { cellWidth: 36, halign: 'left' },
      },
      rowPageBreak: 'avoid',
      willDrawPage: (hook) => {
        if (hook.pageNumber > 1) drawCompactPageHeader(doc, headerOptions);
      },
      didParseCell: (hook) => {
        if (hook.section !== 'body') return;
        const column = hook.column.index;
        if (column === 2) {
          const style = STATUS_STYLES[String(hook.cell.raw).split('\n')[0]];
          if (style) {
            hook.cell.styles.fillColor = style.fill;
            hook.cell.styles.textColor = style.text;
          }
        }
        if (column === 3 && hook.cell.raw !== 'No submission in selected period') {
          hook.cell.styles.textColor = [21, 128, 61];
        }
        if (column === 4 && hook.cell.raw !== 'None') {
          hook.cell.styles.fillColor = [255, 241, 242];
          hook.cell.styles.textColor = [190, 18, 60];
        }
        if (column === 5 && hook.cell.raw !== '-') {
          hook.cell.styles.fillColor = [245, 243, 255];
          hook.cell.styles.textColor = [109, 40, 217];
        }
      },
    });
  }

  if (sheetDetails.length) {
    doc.addPage();
    doc.setFont('helvetica', 'bold');
    doc.setFontSize(11);
    doc.setTextColor(15, 23, 42);
    doc.text('Submission Sheet Details', 10, 18);
    doc.setFont('helvetica', 'normal');
    doc.setFontSize(7);
    doc.setTextColor(100, 116, 139);
    doc.text(`${sheetDetails.length} sheet record(s) in the selected report. Proof links open the uploaded file.`, 10, 23);

    autoTable(doc, {
      startY: 27,
      margin: { top: 16, right: 10, bottom: 14, left: 10 },
      head: [[
        '#',
        'Student',
        'Student ID',
        'Date',
        'Subject',
        'Qs',
        'Sheet / Topic',
        'Proof',
      ]],
      body: sheetDetails.map((sheet, index) => [
        index + 1,
        sheet.studentName,
        sheet.studentId,
        displayDate(sheet.date),
        sheet.subject,
        sheet.count,
        sheet.sheetName,
        sheet.proofUrl ? 'Open proof' : '-',
      ]),
      theme: 'grid',
      styles: {
        font: 'helvetica',
        fontSize: 7,
        cellPadding: 1.2,
        valign: 'middle',
        overflow: 'linebreak',
        lineColor: [226, 232, 240],
        lineWidth: 0.15,
      },
      headStyles: {
        fillColor: [30, 64, 175],
        textColor: 255,
        fontStyle: 'bold',
        fontSize: 7,
        halign: 'center',
        valign: 'middle',
        cellPadding: 1.4,
      },
      alternateRowStyles: { fillColor: [248, 250, 252] },
      columnStyles: {
        0: { cellWidth: 8, halign: 'center', textColor: [100, 116, 139] },
        1: { cellWidth: 42, halign: 'left', fontStyle: 'bold' },
        2: { cellWidth: 22, halign: 'left' },
        3: { cellWidth: 25, halign: 'left' },
        4: { cellWidth: 18, halign: 'left' },
        5: { cellWidth: 10, halign: 'center', fontStyle: 'bold' },
        6: { cellWidth: 128, halign: 'left' },
        7: { cellWidth: 24, halign: 'center' },
      },
      rowPageBreak: 'avoid',
      willDrawPage: (hook) => {
        if (hook.pageNumber > 1) drawCompactPageHeader(doc, headerOptions);
      },
      didParseCell: (hook) => {
        if (hook.section === 'body' && hook.column.index === 7 && hook.cell.raw === 'Open proof') {
          hook.cell.styles.textColor = [37, 99, 235];
          hook.cell.styles.fontStyle = 'bold';
        }
      },
      didDrawCell: (hook) => {
        if (hook.section !== 'body' || hook.column.index !== 7) return;
        const proofUrl = sheetDetails[hook.row.index]?.proofUrl;
        if (!proofUrl) return;
        doc.link(
          hook.cell.x + 1,
          hook.cell.y + 1,
          Math.max(1, hook.cell.width - 2),
          Math.max(1, hook.cell.height - 2),
          { url: proofUrl },
        );
      },
    });
  }

  const pages = doc.internal.getNumberOfPages();
  for (let page = 1; page <= pages; page += 1) {
    doc.setPage(page);
    doc.setFont('helvetica', 'normal');
    doc.setFontSize(6.5);
    doc.setTextColor(100, 116, 139);
    doc.text(
      `Generated ${new Date().toLocaleString('en-IN')}  |  Page ${page} of ${pages}`,
      10,
      doc.internal.pageSize.getHeight() - 6,
    );
    doc.text(
      'Ujjwal Pathak Mentorship - Batch / Group Report',
      doc.internal.pageSize.getWidth() - 10,
      doc.internal.pageSize.getHeight() - 6,
      { align: 'right' },
    );
  }

  const filename = `solved-questions-report-${fromDate}-to-${toDate}.pdf`;
  doc.save(filename);
  return filename;
}
