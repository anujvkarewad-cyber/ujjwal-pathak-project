import { readFile, writeFile } from "node:fs/promises";

const path = process.argv[2] || "app.js";
let source = await readFile(path, "utf8");

const evaluatedAnchor =
  '              <div style="font-size: 20px; margin-bottom: 10px;">Marks: <b style="color: #047857;">${test.lastScore} / ${maxMarks || test.lastTotal || "?"}</b></div>';
const evaluatedMaterials = `${evaluatedAnchor}
              <div class="test-material-links" style="display:flex;gap:8px;flex-wrap:wrap;justify-content:center;margin:12px 0;">
                ${'${meta.paperUrl ? `<a class="btn-primary sm" href="${escapeHtml(meta.paperUrl)}" target="_blank" rel="noopener">📄 Open Question Paper</a>` : ""}'}
                ${'${meta.answerSheetUrl ? `<a class="btn-primary sm" href="${escapeHtml(meta.answerSheetUrl)}" target="_blank" rel="noopener" style="background:#10b981;color:white;">📝 Open Answer Sheet</a>` : meta.answerSheetText ? `<div class="test-answer-text">${escapeHtml(meta.answerSheetText).replace(/\\n/g, \'<br>\')}</div>` : ""}'}
                ${'${meta.markingSchemeUrl ? `<a class="btn-primary sm" href="${escapeHtml(meta.markingSchemeUrl)}" target="_blank" rel="noopener">📘 Suggested / Marking Scheme</a>` : ""}'}
              </div>
              ${'${meta.markingScheme ? `<div class="test-marking-scheme" style="text-align:left;margin:14px 0;padding:12px;background:#fff;border-radius:8px;"><b>Suggested / Marking Scheme</b><div>${escapeHtml(meta.markingScheme).replace(/\\n/g, \'<br>\')}</div></div>` : ""}'}
`;

if (!source.includes('class="test-material-links"')) {
  if (!source.includes(evaluatedAnchor))
    throw new Error("Could not find evaluated-card marks anchor in app.js");
  source = source.replace(evaluatedAnchor, evaluatedMaterials);
}

const uploadSuccessAnchor =
  '              <p style="color:#2563eb; font-weight:bold; margin-bottom:15px;">✅ Answer Uploaded Successfully!</p>';
const postUploadMaterials = `${uploadSuccessAnchor}
              ${'${meta.paperUrl ? `<a class="btn-primary sm" href="${escapeHtml(meta.paperUrl)}" target="_blank" rel="noopener" style="display:inline-block;margin:0 8px 12px 0;">📄 Open Question Paper</a>` : ""}'}
              ${'${meta.markingSchemeUrl ? `<a class="btn-primary sm" href="${escapeHtml(meta.markingSchemeUrl)}" target="_blank" rel="noopener" style="display:inline-block;margin:0 8px 12px 0;">📘 Suggested / Marking Scheme</a>` : ""}'}
              ${'${meta.markingScheme ? `<div class="test-marking-scheme" style="margin:0 0 14px;padding:12px;background:#f8fafc;border-radius:8px;"><b>Suggested / Marking Scheme</b><div>${escapeHtml(meta.markingScheme).replace(/\\n/g, \'<br>\')}</div></div>` : ""}'}
`;
if (
  !source.includes("✅ Answer Uploaded Successfully!") ||
  source.includes('data-testid="post-upload-materials"')
) {
  if (!source.includes("✅ Answer Uploaded Successfully!"))
    throw new Error("Could not find post-upload success anchor in app.js");
} else if (!source.includes(postUploadMaterials)) {
  source = source.replace(uploadSuccessAnchor, postUploadMaterials);
}

await writeFile(path, source);
