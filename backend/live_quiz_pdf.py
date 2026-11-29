"""Daily MCQ PDF parser for Live Quiz authoring.

Extracts structured multiple-choice questions (prompt, options A-D, correctOptionId,
explanation, marks) from a Daily MCQ PDF that contains both Questions and
Answer Key / Solutions (inline after each question or in an Answer Key section
at the end of the PDF).

Two complementary extractors work together:
1. Deterministic parser (`parse_mcqs_from_text`): parses numbered questions,
   options A-D, inline answers (`Ans: B`, `Answer: (c)`), and end-of-PDF
   Answer Key / Solutions tables (`1. (B)`, `Q2 - D`, etc.). Works offline with
   zero external API dependency.
2. Groq JSON parser (`parse_mcqs_with_ai`): when `GROQ_API_KEY` is configured,
   extracts clean prompts (including case-scenario stems), options, answer keys,
   and explanations, then cross-fills any missing keys from the deterministic
   Answer Key map.
"""
from __future__ import annotations

import io
import json
import logging
import os
import re
from typing import Any, Optional

logger = logging.getLogger(__name__)

VALID_LETTERS = ("A", "B", "C", "D")
GROQ_PARSE_MODELS = [
    m.strip()
    for m in (
        os.environ.get("LIVE_QUIZ_GROQ_MODELS")
        or "openai/gpt-oss-120b,qwen/qwen3.8-27b,openai/gpt-oss-20b"
    ).split(",")
    if m.strip()
]
GROQ_VISION_MODEL = os.environ.get("LIVE_QUIZ_VISION_MODEL") or "qwen/qwen3.8-27b"


def _extract_json_dict(raw_content: str) -> Optional[dict[str, Any]]:
    """Parse JSON object from LLM output, stripping markdown code fences if present."""
    if not raw_content:
        return None
    text = raw_content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
        text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(text[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return None


def _normalize_pdf_glyphs(raw: str) -> str:
    """Restore subset-font minus signs encoded as NUL bytes and normalize bullet glyphs."""
    if not raw:
        return ""
    txt = raw.replace("\r\n", "\n").replace("\r", "\n")
    txt = txt.replace("\u00a0", " ")
    for b_ch in ("\uf0b7", "\uf0a7", "\u2022", "\u25cf", "\u25aa", "\u2023", "\u00b7"):
        txt = txt.replace(b_ch, "•")
    if "\x00" in txt:
        # Subset fonts in coaching PDFs often encode Unicode minus '−' (U+2212) as '\x00'
        txt = re.sub(r"(?<=\S)[ \t]*\x00[ \t]*(?=\S)", " − ", txt)
        txt = re.sub(r"(?:^|(?<=[\(\[\s]))\x00(?=\d)", "−", txt)
        txt = txt.replace("\x00", " ")
    return txt


_EDGE_Q_START_RE = re.compile(
    r"^(?:(?:Q(?:uestion)?\.?|MCQ\.?|Ans(?:wer)?\.?|Sol(?:ution)?\.?)\s*(?:No\.?)?\s*[\.\-\–\—\:\#]?\s*\d{1,3}\b"
    r"|(?:[MCPTI])\s*[\-\–\—\.]\s*\d{1,3}\b"
    r"|\(\d{1,3}\)|\d{1,3}\s*[\.\)\:\-\–\—•\|]"
    r"|\([ABCDabcd]\)|[ABCDabcd][\.\)]\s"
    r"|(?:Answer\s*Key|Suggested\s*(?:Answers?|Explanations?)|Case\s*(?:Scenario|Study)|Solution|Answer|Explanation|Working|Particulars)\b)",
    re.IGNORECASE,
)
_OPT_CELL_ONLY_RE = re.compile(
    r"^(?:Option\s*|Ans(?:wer)?\s*[:\-]?\s*)?\(?[ABCDabcd]\)?$",
    re.IGNORECASE,
)
_Q_CELL_ONLY_RE = re.compile(
    r"^(?:(?:Q(?:uestion)?\.?|MCQ\.?)\s*(?:No\.?)?\s*[\.\-\–\—\:\#]?\s*|(?:[MCPTI])\s*[\-\–\—\.]\s*)?\d{1,3}$",
    re.IGNORECASE,
)


def _strip_running_page_chrome(pages: list[str]) -> list[str]:
    """Remove repeated running headers/footers and standalone edge page numbers across multi-page PDFs."""
    if len(pages) < 2:
        return pages

    def _chrome_sig(line: str) -> str:
        s = re.sub(r"\s+", " ", line.strip())
        # Strip trailing/leading "| 2", "• 3", "- 4 -", "Page 2"
        s = re.sub(r"(?:\s*[\|\•\-\–\—]\s*)?\b(?:page\s*)?\d{1,3}\s*$", "", s, flags=re.I).strip()
        s = re.sub(r"^\d{1,3}\s*[\|\•\-\–\—]\s*", "", s).strip()
        return s.lower()

    sig_page_hits: dict[str, int] = {}
    for pg in pages:
        non_empty = [ln.strip() for ln in pg.splitlines() if ln.strip()]
        edge_candidates = non_empty[:4] + (non_empty[-2:] if len(non_empty) > 4 else [])
        seen_on_page: set[str] = set()
        for ln in edge_candidates:
            if _EDGE_Q_START_RE.match(ln):
                continue
            sig = _chrome_sig(ln)
            if len(sig) >= 6 and re.search(r"[a-z]", sig):
                seen_on_page.add(sig)
        for sig in seen_on_page:
            sig_page_hits[sig] = sig_page_hits.get(sig, 0) + 1

    repeated_sigs = {sig for sig, cnt in sig_page_hits.items() if cnt >= 2}

    cleaned_pages: list[str] = []
    for pg in pages:
        lines = pg.splitlines()
        # Identify indices of first 5 and last 3 non-empty lines
        non_empty_idx = [i for i, ln in enumerate(lines) if ln.strip()]
        top_set = set(non_empty_idx[:5])
        bot_set = set(non_empty_idx[-3:])
        edge_set = top_set | bot_set

        kept: list[str] = []
        for idx_l, ln in enumerate(lines):
            stripped = ln.strip()
            if stripped and idx_l in edge_set:
                if not _EDGE_Q_START_RE.match(stripped):
                    sig = _chrome_sig(stripped)
                    if sig in repeated_sigs:
                        continue
                # Bare 1-3 digit page number at page top/bottom (unless followed by an option cell "(B)")
                if re.match(r"^\d{1,3}$", stripped):
                    nxt_non_empty = ""
                    for k in range(idx_l + 1, len(lines)):
                        if lines[k].strip():
                            nxt_non_empty = lines[k].strip()
                            break
                    if not _OPT_CELL_ONLY_RE.match(nxt_non_empty):
                        continue
            kept.append(ln)
        cleaned_pages.append("\n".join(kept))
    return cleaned_pages


def extract_pdf_pages_text(pdf_bytes: bytes) -> tuple[list[str], list[str]]:
    """Extract per-page UTF-8 text from PDF bytes using PyMuPDF + pypdf (+ pikepdf repair fallback)."""
    warnings: list[str] = []
    if not pdf_bytes or b"%PDF" not in pdf_bytes[:1024]:
        raise ValueError("Uploaded file is not a valid PDF document.")
    if not pdf_bytes.startswith(b"%PDF"):
        idx = pdf_bytes.find(b"%PDF")
        pdf_bytes = pdf_bytes[idx:]

    def _strip_page_artifacts(page_txt: str) -> str:
        if not page_txt:
            return ""
        txt = _normalize_pdf_glyphs(page_txt)
        # Strip standalone "Page X of Y" or zero-padded footer/header numbers (e.g. "01", "05") at page edges
        txt = re.sub(r"(?im)^\s*page\s*\d{1,3}(?:\s*(?:of|/)\s*\d{1,3})?\s*$", "", txt)
        txt = re.sub(r"^\s*0\d{1,2}\s*\n", "", txt)
        txt = re.sub(r"\n\s*0\d{1,2}\s*$", "", txt)
        # Unglue page numbers stuck onto trailing compact answer keys e.g. "12-C05" -> "12-C"
        txt = re.sub(
            r"(?im)(\b(?:[MCPTI]\s*[\-\.]\s*)?\d{1,3}\s*[\-\–\—\.\)\:\=\|•]\s*\(?[ABCDabcd]\)?)0?\d{1,2}([ \t]*)$",
            r"\1\2",
            txt,
        )
        return txt

    def _read_with_pymupdf(raw: bytes) -> list[str]:
        import pymupdf

        out: list[str] = []
        with pymupdf.open(stream=raw, filetype="pdf") as doc:
            for page in doc:
                try:
                    base_txt = _strip_page_artifacts(page.get_text("text") or "")
                    # `page.get_text("text")` already extracts table cells in vertical reading order;
                    # only synthesize paired tokens when a horizontal 2-row answer-key table has Q-IDs
                    # across one row and option letters (A-D) across the row beneath it.
                    try:
                        tf = page.find_tables()
                        paired_key_lines: list[str] = []
                        for tbl in getattr(tf, "tables", []) or []:
                            rows = tbl.extract() or []
                            for r_idx in range(len(rows) - 1):
                                r_top = [
                                    _normalize_pdf_glyphs(str(c or "")).strip()
                                    for c in (rows[r_idx] or [])
                                ]
                                r_bot = [
                                    _normalize_pdf_glyphs(str(c or "")).strip()
                                    for c in (rows[r_idx + 1] or [])
                                ]
                                if len(r_top) >= 2 and len(r_top) == len(r_bot):
                                    pairs = [
                                        f"{q_c} | {a_c}"
                                        for q_c, a_c in zip(r_top, r_bot)
                                        if _Q_CELL_ONLY_RE.match(q_c) and _OPT_CELL_ONLY_RE.match(a_c)
                                    ]
                                    if len(pairs) >= 2:
                                        paired_key_lines.extend(pairs)
                        if paired_key_lines:
                            base_txt = base_txt + "\n" + "\n".join(paired_key_lines)
                    except Exception:
                        pass
                    out.append(base_txt)
                except Exception:
                    out.append("")
        return out

    def _read_with_pypdf(raw: bytes) -> list[str]:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:
                pass
        out: list[str] = []
        for page in reader.pages:
            try:
                out.append(_strip_page_artifacts(page.extract_text() or ""))
            except Exception:
                out.append("")
        return out

    def _merge_best_pages(raw: bytes) -> list[str]:
        mupdf_pages: Optional[list[str]] = None
        pypdf_pages: Optional[list[str]] = None
        last_err: Optional[Exception] = None

        try:
            mupdf_pages = _read_with_pymupdf(raw)
        except Exception as exc:
            last_err = exc

        try:
            pypdf_pages = _read_with_pypdf(raw)
        except Exception as exc:
            last_err = exc

        if mupdf_pages is None and pypdf_pages is None:
            raise last_err or RuntimeError("PDF reader unavailable")
        if mupdf_pages is None:
            return pypdf_pages or []
        if pypdf_pages is None:
            return mupdf_pages

        total_len = max(len(mupdf_pages), len(pypdf_pages))
        merged: list[str] = []
        for i in range(total_len):
            a = mupdf_pages[i] if i < len(mupdf_pages) else ""
            b = pypdf_pages[i] if i < len(pypdf_pages) else ""
            # Prefer PyMuPDF layout unless pypdf extracted noticeably more glyphs on that page
            if len(b.strip()) > len(a.strip()) * 1.15 and len(b.strip()) > 30:
                merged.append(b)
            else:
                merged.append(a if a.strip() else b)
        return merged

    try:
        pages = _merge_best_pages(pdf_bytes)
    except Exception as first_err:
        try:
            import pikepdf

            buf = io.BytesIO()
            with pikepdf.open(io.BytesIO(pdf_bytes)) as pdf_doc:
                pdf_doc.save(buf)
            pages = _merge_best_pages(buf.getvalue())
            warnings.append("Repaired PDF structure via pikepdf before text extraction.")
        except Exception:
            raise ValueError(f"Could not read PDF pages: {type(first_err).__name__}") from None

    pages = _strip_running_page_chrome(pages)
    return pages, warnings


def _clean_text(raw: str, preserve_column_gaps: bool = False) -> str:
    text = _normalize_pdf_glyphs(raw or "")
    # Collapse excessive blank lines while optionally preserving 2-space column gaps for 2x2 option grids
    if preserve_column_gaps:
        text = re.sub(r"\t+", "  ", text)
        text = re.sub(r" {2,}", "  ", text)
    else:
        text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _normalize_letter(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    s = str(raw).strip().upper()
    s = re.sub(r"^[\(\[\{]|[\)\]\}\.\:\-]+$", "", s).strip()
    if s in VALID_LETTERS:
        return s
    if s in {"1", "2", "3", "4"}:
        return VALID_LETTERS[int(s) - 1]
    m = re.match(r"^(?:OPTION\s*)?([ABCD])\b", s)
    if m:
        return m.group(1)
    return None


_HAS_FOUR_OPTIONS_QUICK_RE = re.compile(
    r"(?is)(?:^|\n|\s)(?:\([Aa]\)|\[[Aa]\]|[Aa][\.\)])\s*\S.+?"
    r"(?:\([Bb]\)|\[[Bb]\]|[Bb][\.\)])\s*\S.+?"
    r"(?:\([Cc]\)|\[[Cc]\]|[Cc][\.\)])\s*\S",
)

_ANSWER_HEADING_RE = re.compile(
    r"(?im)^[ \t]*(?:(?:chapter|ch\.?|unit|topic|part|module|as|ind\s*as|sa|section)\s*[\w\-\.\:\s]{0,35}?[\—\–\-\:\|•]\s*)?"
    r"(?:"
    r"answer\s*key(?:\s*(?:&|and|/)\s*(?:suggested\s*)?(?:solutions?|explanations?))?"
    r"|suggested\s*(?:answers?|explanations?|solutions?)"
    r"|answers?\s*(?:&|and|/)\s*(?:solutions?|explanations?)"
    r"|answer\s*sheet"
    r"|(?:detailed\s+)?solutions?\s*(?:&|and)\s*explanations?"
    r")"
    r"(?:\s*[\—\–\-\:\(\|•]\s*[^\n]{0,55})?\s*:?\s*$"
)


def _is_chapter_restart(qnum: int, prev_qnum: int, seen_in_run: set[int]) -> bool:
    """Detect when question/answer numbering restarts in a mixed multi-chapter PDF."""
    if not seen_in_run:
        return False
    if qnum in seen_in_run:
        return True
    if prev_qnum >= 2 and qnum == 1:
        return True
    if prev_qnum >= 4 and qnum < prev_qnum and qnum <= 3:
        return True
    return False


def _build_question_chapter_runs(
    questions: list[dict[str, Any]],
) -> tuple[list[dict[int, dict[str, Any]]], list[tuple[int, int]]]:
    """Group sequential questions into chapter runs whenever numbering restarts (e.g. 1..15 then 1..12).
    Returns (runs, coords) where coords[i] == (run_idx, qnum) for questions[i]."""
    coords: list[tuple[int, int]] = []
    runs: list[dict[int, dict[str, Any]]] = []
    cur_run: dict[int, dict[str, Any]] = {}
    seen: set[int] = set()
    prev_qnum = 0

    for idx, q in enumerate(questions, start=1):
        qnum = int(q.get("number") or idx) if str(q.get("number") or "").isdigit() else idx
        if _is_chapter_restart(qnum, prev_qnum, seen):
            runs.append(cur_run)
            cur_run = {}
            seen = set()
        cur_run[qnum] = q
        seen.add(qnum)
        prev_qnum = qnum
        coords.append((len(runs), qnum))

    if cur_run:
        runs.append(cur_run)
    return runs, coords


def _build_answer_chapter_runs(
    ordered_entries: list[tuple[int, dict[str, str]]],
    expected_run_count: int = 0,
) -> list[dict[int, dict[str, str]]]:
    """Segment ordered answer hits into chapter runs on restarted numbering, while merging
    within-chapter Quick-Key + Detailed-Explanation repeats when answers match."""
    if not ordered_entries:
        return []

    # Step A: Segment into raw runs whenever qnum restarts
    raw_runs: list[dict[int, dict[str, str]]] = []
    cur_run: dict[int, dict[str, str]] = {}
    seen: set[int] = set()
    prev_qnum = 0

    for qnum, payload in ordered_entries:
        ans = _normalize_letter(payload.get("answer"))
        exp = (payload.get("explanation") or "").strip()
        if not ans and not exp:
            continue
        # Adjacent duplicate at exact same qnum (e.g. reprinted MCQ + explicit block) -> enrich in place
        if qnum == prev_qnum and qnum in cur_run and (not ans or cur_run[qnum].get("answer") == ans):
            if ans and not cur_run[qnum].get("answer"):
                cur_run[qnum]["answer"] = ans
            if exp and _is_better_explanation(exp, cur_run[qnum].get("explanation") or ""):
                cur_run[qnum]["explanation"] = exp
            continue
        if _is_chapter_restart(qnum, prev_qnum, seen):
            raw_runs.append(cur_run)
            cur_run = {}
            seen = set()
        entry = cur_run.setdefault(qnum, {"answer": "", "explanation": ""})
        if ans and not entry.get("answer"):
            entry["answer"] = ans
        if exp and _is_better_explanation(exp, entry.get("explanation") or ""):
            entry["explanation"] = exp
        seen.add(qnum)
        prev_qnum = qnum

    if cur_run:
        raw_runs.append(cur_run)

    if len(raw_runs) <= 1:
        return raw_runs

    # Step B: Merge Quick-Key table + Detailed-Explanation pairs of the SAME chapter
    # (identical answers on shared qnums, where one run was a bare key strip without explanations),
    # while never dropping below expected_run_count when multiple question chapters exist.
    merged: list[dict[int, dict[str, str]]] = []
    total_raw = len(raw_runs)
    for r_idx, r_map in enumerate(raw_runs):
        remaining_after = total_raw - (r_idx + 1)
        if merged:
            prev_map = merged[-1]
            common = set(prev_map.keys()) & set(r_map.keys())
            would_underflow = expected_run_count > 0 and (len(merged) + remaining_after) < expected_run_count
            if not would_underflow and len(common) >= 2:
                same_answers = all(
                    (prev_map[k].get("answer") or "") == (r_map[k].get("answer") or "")
                    for k in common
                    if prev_map[k].get("answer") and r_map[k].get("answer")
                )
                prev_bare = sum(1 for k in common if not (prev_map[k].get("explanation") or "").strip()) >= len(common) - 1
                cur_bare = sum(1 for k in common if not (r_map[k].get("explanation") or "").strip()) >= len(common) - 1
                if same_answers and (prev_bare or cur_bare):
                    for qk, qv in r_map.items():
                        dest = prev_map.setdefault(qk, {"answer": "", "explanation": ""})
                        if qv.get("answer") and not dest.get("answer"):
                            dest["answer"] = qv["answer"]
                        if qv.get("explanation") and _is_better_explanation(
                            qv["explanation"], dest.get("explanation") or ""
                        ):
                            dest["explanation"] = qv["explanation"]
                    continue
        merged.append(dict(r_map))
    return merged


def _extract_answer_key_section_with_runs(
    full_text: str,
) -> tuple[str, dict[int, dict[str, str]], list[dict[int, dict[str, str]]]]:
    """Split main question body from trailing Answer Key / Solutions section(s) if present,
    returning (body_text, flat_key_map, answer_chapter_runs)."""
    key_map: dict[int, dict[str, str]] = {}
    ans_runs: list[dict[int, dict[str, str]]] = []
    body_text = full_text

    matches = list(_ANSWER_HEADING_RE.finditer(full_text))
    answer_section = ""
    if matches:
        split_match = None
        for hm in matches:
            if hm.start() > 25 and not _HAS_FOUR_OPTIONS_QUICK_RE.search(full_text[hm.end() :]):
                split_match = hm
                break
        if split_match is None and matches[-1].start() > 25:
            split_match = matches[-1]
        if split_match is not None:
            body_text = full_text[: split_match.start()].strip()
            answer_section = full_text[split_match.end() :].strip()

    scan_target = answer_section if answer_section else full_text

    if answer_section:
        sec_map, sec_ordered = parse_answer_key_with_order(answer_section, _skip_reprinted_mcqs=True)
        ans_runs = _build_answer_chapter_runs(sec_ordered)
        for qnum, val in sec_map.items():
            entry = key_map.setdefault(qnum, {})
            if val.get("answer"):
                entry["answer"] = val["answer"]
            if val.get("explanation"):
                entry["explanation"] = val["explanation"][:1200]

    # Also catch inline compact grid anywhere at bottom e.g. "1-A 2-B 3-C 4-D" or "M-1 (b) M-2 (a)"
    grid_re = re.compile(
        r"(?i)\b(?:[MCPTI]\s*[\-\.]\s*)?(\d{1,3})\s*(?:[\-\:\=•\|]\s*|\s+\()([ABCD])\)?\b"
    )
    grid_hits = list(grid_re.finditer(scan_target))
    if len(grid_hits) >= 3:
        if not ans_runs:
            grid_ordered: list[tuple[int, dict[str, str]]] = []
            for m in grid_hits:
                qnum = int(m.group(1))
                ans = _normalize_letter(m.group(2))
                if 1 <= qnum <= 300 and ans:
                    grid_ordered.append((qnum, {"answer": ans, "explanation": ""}))
            ans_runs = _build_answer_chapter_runs(grid_ordered)
        for m in grid_hits:
            qnum = int(m.group(1))
            ans = _normalize_letter(m.group(2))
            if 1 <= qnum <= 300 and ans:
                key_map.setdefault(qnum, {}).setdefault("answer", ans)

    return body_text, key_map, ans_runs


def _extract_answer_key_section(full_text: str) -> tuple[str, dict[int, dict[str, str]]]:
    body_text, key_map, _ = _extract_answer_key_section_with_runs(full_text)
    return body_text, key_map


_CASE_START_RE = re.compile(
    r"(?im)(?:^|\n)\s*("
    r"(?:Integrated\s+)?Case\s*(?:Scenario|Study)(?:\s*(?:No\.?)?\s*[\-\:\#]?\s*[IVXLCDM\d]+)?"
    r"|(?:Read|Based\s+on)\s+the\s+following\s+(?:integrated\s+)?(?:case\s*)?(?:scenario|study|passage|facts|information)\b"
    r"|Directions?\s*(?:for\s*)?(?:(?:MCQ|Q(?:uestion)?|[MCPTI])s?\.?\s*(?:Nos?\.?)?\s*[\-\.]?\s*)?\d{1,3}\s*(?:to|[\-\–\—])\s*(?:[MCPTI]\s*[\-\.]\s*)?\d{1,3}\b"
    r")"
)

_STANDALONE_DIVIDER_RE = re.compile(
    r"(?im)(?:^|\n)\s*(?:Part\s*[\-\:]?\s*[A-Z0-9]+\s*[\-\:]\s*)?(?:Standalone|Independent|Direct|Individual)\s+MCQs?\b.*$"
)

_CASE_Q_RANGE_RE = re.compile(
    r"(?i)(?:answer\s+(?:the\s+following\s+)?|for\s+|refer(?:ring)?\s+to\s+)?"
    r"(?:(?:MCQs?|Q(?:uestion)?s?)\s*(?:Nos?\.?)?\s*[\.\-\:]?\s*)?"
    r"(?:(?:[MCPTI]|Q|MCQ)\s*[\-\–\—\.]\s*)?(\d{1,3})"
    r"\s*(?:to|[\-\–\—]|through)\s*"
    r"(?:(?:MCQs?|Q(?:uestion)?s?)\s*(?:Nos?\.?)?\s*[\.\-\:]?\s*)?"
    r"(?:(?:[MCPTI]|Q|MCQ)\s*[\-\–\—\.]\s*)?(\d{1,3})\b"
)


def _parse_case_block(raw_case_block: str, default_start_q: int) -> Optional[dict[str, Any]]:
    """Extract {'caseTitle', 'caseStudy', 'startQ', 'endQ'} from a Case Scenario text block."""
    txt = re.sub(r" {2,}", " ", (raw_case_block or "")).strip()
    if len(txt) < 25:
        return None
    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
    if not lines:
        return None

    first_line = lines[0]
    title_m = re.match(
        r"(?i)^((?:Integrated\s+)?Case\s*(?:Scenario|Study)(?:\s*(?:No\.?)?\s*[\-\:\#]?\s*[IVXLCDM\d]+)?)\s*[\:\-\–\—•]?\s*(.*)$",
        first_line,
    )
    if title_m:
        case_title = re.sub(r"\s+", " ", title_m.group(1)).strip()
        rem_first = title_m.group(2).strip()
        body_lines = ([rem_first] if rem_first else []) + lines[1:]
        case_body = "\n".join(body_lines).strip() or txt
    else:
        case_title = "Case Scenario"
        case_body = txt

    start_q = default_start_q
    end_q: Optional[int] = None
    range_m = _CASE_Q_RANGE_RE.search(txt)
    if range_m:
        q1, q2 = int(range_m.group(1)), int(range_m.group(2))
        if 1 <= q1 <= q2 <= 300 and (q2 - q1) <= 25:
            start_q, end_q = q1, q2

    if len(case_body) < 20:
        return None

    return {
        "caseTitle": case_title[:200],
        "caseStudy": case_body[:12000],
        "startQ": start_q,
        "endQ": end_q if end_q is not None else (start_q + 4),
    }


def _find_option_sequence(content: str) -> list[re.Match[str]]:
    """Locate sequential options A..D, supporting vertical, 2x2 double-spaced, AND single-spaced inline grids."""
    strict_pat = re.compile(
        r"(?:^|\n|\s{2,})(?:\(([A-Da-d])\)\s*|\[([A-Da-d])\]\s*|([A-Da-d])[\.\)]\s+)",
    )
    strict_hits = list(strict_pat.finditer(content))
    best_seq: list[re.Match[str]] = []
    for idx, om in enumerate(strict_hits):
        letter = (om.group(1) or om.group(2) or om.group(3) or "").upper()
        if letter == "A":
            seq = [om]
            expected_next = ["B", "C", "D"]
            for nxt in strict_hits[idx + 1 :]:
                nl = (nxt.group(1) or nxt.group(2) or nxt.group(3) or "").upper()
                if expected_next and nl == expected_next[0]:
                    seq.append(nxt)
                    expected_next.pop(0)
            if len(seq) == 4:
                return seq
            if len(seq) >= 2 and len(seq) > len(best_seq):
                best_seq = seq

    # Fallback for 2x2 or 1x4 option rows where PDF text extraction collapsed inter-column gap to 1 space:
    # Anchor on the LAST line-start "(a)" / "A." / "[A]" so parenthetical "(a)" inside prose stem isn't mistaken.
    line_start_a = list(
        re.finditer(r"(?:^|\n)\s*(?:\(([Aa])\)\s*|\[([Aa])\]\s*|([Aa])[\.\)]\s+)", content)
    )
    if line_start_a:
        flex_pat = re.compile(
            r"(?:^|\n|\s+)(?:\(([A-Da-d])\)\s*|\[([A-Da-d])\]\s*|([A-Da-d])[\.\)]\s+)",
        )
        for a_anchor in reversed(line_start_a):
            sub_hits = list(flex_pat.finditer(content, a_anchor.start()))
            if not sub_hits:
                continue
            seq_f: list[re.Match[str]] = []
            expected_f = ["A", "B", "C", "D"]
            for fh in sub_hits:
                fl = (fh.group(1) or fh.group(2) or fh.group(3) or "").upper()
                if expected_f and fl == expected_f[0]:
                    seq_f.append(fh)
                    expected_f.pop(0)
            if len(seq_f) == 4 or len(seq_f) > len(best_seq):
                return seq_f

    return best_seq


_Q_BLOCK_SPLIT_RE = re.compile(
    r"(?m)(?=^\s*(?:"
    r"(?:Q(?:uestion)?\.?|MCQ\.?)\s*(?:No\.?)?\s*[\.\-\–\—\:\#]?\s*\d{1,3}\s*[\.\)\:\-\–\—•]?"
    r"|(?:[MCPTI])\s*[\-\–\—\.]\s*\d{1,3}\s*[\.\)\:\-\–\—•]?"
    r"|\(\d{1,3}\)"
    r"|\d{1,3}\s*[\.\)]"
    r")\s+\S)"
)


def _split_interleaved_chapter_segments(cleaned: str) -> list[str]:
    """Detect combined PDFs where Chapter 1 Questions + Chapter 1 Answer Key are followed by
    Chapter 2 Questions + Chapter 2 Answer Key, returning isolated per-chapter segments."""
    segments: list[str] = []
    cursor = 0
    n = len(cleaned)
    while cursor < n:
        sub = cleaned[cursor:]
        headings = list(_ANSWER_HEADING_RE.finditer(sub))
        if not headings:
            segments.append(sub)
            break
        split_done = False
        for hm in headings:
            if hm.start() <= 25:
                continue
            before_h = sub[: hm.start()]
            after_h = sub[hm.end() :]
            if not _HAS_FOUR_OPTIONS_QUICK_RE.search(before_h):
                continue
            if not _HAS_FOUR_OPTIONS_QUICK_RE.search(after_h):
                continue
            # Find where this mid-document Answer Key ends and the NEXT chapter's 4-option MCQs start
            next_q_offset: Optional[int] = None
            for qm in _Q_BLOCK_SPLIT_RE.finditer(after_h):
                q_start = qm.start()
                if q_start == 0:
                    # Peek up to next block
                    pass
                # Find end of this candidate question block
                nxt_qm = _Q_BLOCK_SPLIT_RE.search(after_h, q_start + 2)
                blk_end = nxt_qm.start() if nxt_qm else len(after_h)
                cand_blk = after_h[q_start:blk_end]
                if len(_find_option_sequence(cand_blk)) >= 3:
                    # Include an immediately preceding Case Scenario / Chapter banner if present within 1500 chars
                    lookback_start = max(0, q_start - 1500)
                    preceding = after_h[lookback_start:q_start]
                    case_prev = list(_CASE_START_RE.finditer(preceding))
                    if case_prev:
                        next_q_offset = hm.end() + lookback_start + case_prev[-1].start()
                    else:
                        chap_m = list(
                            re.finditer(
                                r"(?im)^[ \t]*(?:chapter|ch\.?|unit|module|topic|as\s+\d+|ind\s*as\s+\d+|sa\s+\d+)\b.*$",
                                preceding,
                            )
                        )
                        if chap_m:
                            next_q_offset = hm.end() + lookback_start + chap_m[-1].start()
                        else:
                            next_q_offset = hm.end() + q_start
                    break
            if next_q_offset is not None and next_q_offset > hm.end():
                segments.append(sub[:next_q_offset].strip())
                cursor += next_q_offset
                split_done = True
                break
        if not split_done:
            segments.append(sub)
            break
    return [s for s in segments if s and s.strip()]


def _parse_mcqs_single_segment(
    cleaned: str,
    default_marks: int = 1,
) -> list[dict[str, Any]]:
    body_text, key_map, ans_runs = _extract_answer_key_section_with_runs(cleaned)

    raw_blocks = _Q_BLOCK_SPLIT_RE.split(body_text)
    questions: list[dict[str, Any]] = []
    active_case: Optional[dict[str, Any]] = None
    case_is_fresh_for_next_q = False
    q_run_idx = 0
    seen_qnums_in_run: set[int] = set()
    prev_qnum = 0

    for block in raw_blocks:
        block = block.strip()
        if not block:
            continue
        header_m = re.match(
            r"^\s*(?:"
            r"(?:Q(?:uestion)?\.?|MCQ\.?)\s*(?:No\.?)?\s*[\.\-\–\—\:\#]?\s*(\d{1,3})\s*[\.\)\:\-\–\—•]?"
            r"|(?:[MCPTI])\s*[\-\–\—\.]\s*(\d{1,3})\s*[\.\)\:\-\–\—•]?"
            r"|\((\d{1,3})\)"
            r"|(\d{1,3})\s*[\.\)]"
            r")\s+(.*)$",
            block,
            re.DOTALL | re.IGNORECASE,
        )
        if not header_m:
            # Preamble before Q1: detect shared Case Scenario / Case Study block
            case_m = _CASE_START_RE.search(block)
            if case_m:
                parsed_case = _parse_case_block(block[case_m.start() :], default_start_q=1)
                if parsed_case:
                    active_case = parsed_case
                    case_is_fresh_for_next_q = True
            continue
        qnum = int(
            header_m.group(1) or header_m.group(2) or header_m.group(3) or header_m.group(4)
        )
        content = header_m.group(5).strip()

        # Extract inline Answer / Explanation at the bottom of the question block if present
        inline_ans: Optional[str] = None
        inline_exp = ""

        exp_m = re.search(
            r"(?im)^\s*(?:explanation|reason|solution|working\s*note|hint)\s*[:\-]\s*(.+)$",
            content,
            re.DOTALL,
        )
        if exp_m:
            inline_exp = re.sub(r" {2,}", " ", exp_m.group(1)).strip()[:1200]
            content = content[: exp_m.start()].strip()

        ans_m = re.search(
            r"(?im)(?:^|\n)\s*(?:correct\s*(?:answer|option)|ans(?:wer)?|key)\s*[:\-\=•]?\s*\(?([ABCD])\)?(?:\b|[\s\.\)])(.*)$",
            content,
            re.DOTALL,
        )
        if ans_m:
            inline_ans = _normalize_letter(ans_m.group(1))
            trailing = (ans_m.group(2) or "").strip()
            if trailing and not inline_exp:
                trailing = re.sub(
                    r"(?i)^[\-\–\—\:\.\)•]*\s*(?:explanation|reason|solution)?\s*[:\-]?\s*",
                    "",
                    trailing,
                ).strip()
                if len(trailing) >= 6:
                    inline_exp = re.sub(r" {2,}", " ", trailing)[:1200]
            content = content[: ans_m.start()].strip()

        # Detect explicit marks in prompt, e.g. "(2 Marks)" or "[2 marks]"
        marks = max(1, int(default_marks or 1))
        marks_m = re.search(r"[\(\[]\s*(\d{1,2})\s*marks?\s*[\)\]]", content, re.IGNORECASE)
        if marks_m:
            detected_marks = int(marks_m.group(1))
            if 1 <= detected_marks <= 10:
                marks = detected_marks

        selected_matches = _find_option_sequence(content)
        if len(selected_matches) < 3:
            # Only allow 2-option True/False style items; never treat "2. SECTION\nA. Subtopic\nB. Subtopic" as an MCQ
            if len(selected_matches) == 2:
                o1_preview = content[selected_matches[0].end() : selected_matches[1].start()].strip().lower()
                o2_preview = content[selected_matches[1].end() : selected_matches[1].end() + 40].strip().lower()
                if not (o1_preview in {"true", "false", "yes", "no"} and o2_preview.startswith(("true", "false", "yes", "no"))):
                    continue
            else:
                continue

        prompt_text = re.sub(r" {2,}", " ", content[: selected_matches[0].start()]).strip()
        if not prompt_text:
            continue

        # Detect chapter / section numbering restart (e.g. Ch 1 Q1..Q15 followed by Ch 2 Q1..Q12)
        if _is_chapter_restart(qnum, prev_qnum, seen_qnums_in_run):
            q_run_idx += 1
            seen_qnums_in_run = set()
            if not case_is_fresh_for_next_q:
                active_case = None
            elif active_case and active_case["startQ"] > qnum:
                # Tail case parsed at the end of Ch 1 actually belongs to Q1..Qk of Ch 2!
                span = max(0, active_case["endQ"] - active_case["startQ"])
                active_case["startQ"] = qnum
                active_case["endQ"] = qnum + span
        seen_qnums_in_run.add(qnum)
        prev_qnum = qnum
        case_is_fresh_for_next_q = False

        # Snapshot current active case study for THIS question before checking if a NEW
        # Case Scenario for subsequent questions trails after this question's last option.
        q_case_title = ""
        q_case_study = ""
        if active_case and active_case["startQ"] <= qnum <= active_case["endQ"]:
            q_case_title = active_case["caseTitle"]
            q_case_study = active_case["caseStudy"]
        elif active_case and qnum > active_case["endQ"]:
            active_case = None

        next_case_from_tail: Optional[dict[str, Any]] = None
        clear_case_after_this = False

        options: list[dict[str, str]] = []
        for idx, om in enumerate(selected_matches):
            letter = (om.group(1) or om.group(2) or om.group(3) or "").upper()
            start_pos = om.end()
            end_pos = (
                selected_matches[idx + 1].start()
                if idx + 1 < len(selected_matches)
                else len(content)
            )
            opt_text = content[start_pos:end_pos].strip()
            # On the final option, strip any trailing Case Scenario / Standalone MCQs section header
            # that introduces subsequent questions so Option D stays clean.
            if idx + 1 == len(selected_matches):
                case_tail_m = _CASE_START_RE.search(opt_text)
                if case_tail_m:
                    tail_block = opt_text[case_tail_m.start() :].strip()
                    opt_text = opt_text[: case_tail_m.start()].strip()
                    next_case_from_tail = _parse_case_block(tail_block, default_start_q=qnum + 1)
                div_m = _STANDALONE_DIVIDER_RE.search(opt_text)
                if div_m:
                    opt_text = opt_text[: div_m.start()].strip()
                    clear_case_after_this = True
            # Check if an asterisk or "[Correct]" marks the option directly
            if opt_text.endswith("*") and not inline_ans:
                inline_ans = letter
                opt_text = opt_text[:-1].strip()
            opt_text = re.sub(r" {2,}", " ", opt_text).strip()
            options.append({"id": letter, "text": opt_text})

        # Reject false-positive chapter/summary headings where an "option" spans whole pages or solved blocks
        if any(
            len(o["text"]) > 900 or re.search(r"(?im)^\s*(?:Solution|Question\s+\d+\s*[—–\-:])", o["text"])
            for o in options
        ):
            continue

        if clear_case_after_this:
            active_case = None
        if next_case_from_tail:
            active_case = next_case_from_tail
            case_is_fresh_for_next_q = True

        if len(ans_runs) > 1 and q_run_idx < len(ans_runs):
            key_entry = ans_runs[q_run_idx].get(qnum) or {}
        elif q_run_idx == 0:
            key_entry = (ans_runs[0].get(qnum) if ans_runs else None) or key_map.get(qnum) or {}
        else:
            # Multi-chapter questions with sequential 1..N answer key at the bottom
            global_idx = len(questions) + 1
            key_entry = key_map.get(global_idx) or {}
        final_ans = inline_ans or key_entry.get("answer") or ""
        final_exp = inline_exp or key_entry.get("explanation") or ""

        questions.append(
            {
                "id": f"Q{len(questions) + 1}",
                "number": qnum,
                "caseTitle": q_case_title,
                "caseStudy": q_case_study,
                "prompt": prompt_text,
                "options": options,
                "correctOptionId": final_ans if final_ans in VALID_LETTERS else "",
                "explanation": final_exp,
                "marks": marks,
            }
        )

    return questions


def parse_mcqs_from_text(
    raw_text: str,
    default_marks: int = 1,
) -> list[dict[str, Any]]:
    """Deterministic regex parser for standard numbered, coaching-series, & multi-chapter MCQs + Answer Keys."""
    cleaned = _clean_text(raw_text, preserve_column_gaps=True)
    if not cleaned:
        return []

    segments = _split_interleaved_chapter_segments(cleaned)
    if len(segments) <= 1:
        return _parse_mcqs_single_segment(cleaned, default_marks=default_marks)

    combined_questions: list[dict[str, Any]] = []
    for seg in segments:
        seg_qs = _parse_mcqs_single_segment(seg, default_marks=default_marks)
        for sq in seg_qs:
            sq["id"] = f"Q{len(combined_questions) + 1}"
            combined_questions.append(sq)
    return combined_questions


def _normalize_ai_questions(
    raw_items: list[Any],
    default_marks: int = 1,
    fallback_key_map: Optional[dict[int, dict[str, str]]] = None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    key_map = fallback_key_map or {}
    for idx, item in enumerate(raw_items, start=1):
        if not isinstance(item, dict):
            continue
        prompt = _clean_text(str(item.get("prompt") or item.get("question") or ""))
        if not prompt:
            continue
        case_title = _clean_text(str(item.get("caseTitle") or "")).strip()[:200]
        case_study = _clean_text(
            str(item.get("caseStudy") or item.get("caseScenario") or item.get("passage") or "")
        ).strip()[:12000]
        if case_study and not case_title:
            case_title = "Case Scenario"
        raw_opts = item.get("options") or []
        options: list[dict[str, str]] = []
        if isinstance(raw_opts, dict):
            for letter in VALID_LETTERS:
                val = raw_opts.get(letter) or raw_opts.get(letter.lower())
                if val is not None and str(val).strip():
                    options.append({"id": letter, "text": _clean_text(str(val))})
        elif isinstance(raw_opts, list):
            for o_idx, opt in enumerate(raw_opts[:4]):
                if isinstance(opt, dict):
                    letter = _normalize_letter(opt.get("id") or opt.get("label")) or VALID_LETTERS[o_idx]
                    txt = _clean_text(str(opt.get("text") or opt.get("value") or ""))
                else:
                    letter = VALID_LETTERS[o_idx]
                    txt = _clean_text(re.sub(r"^\s*(?:\([A-Da-d]\)|[A-Da-d][\.\)])\s*", "", str(opt)))
                if txt:
                    options.append({"id": letter, "text": txt})
        if len(options) < 2:
            continue

        qnum = int(item.get("number") or idx) if str(item.get("number") or idx).isdigit() else idx
        ans = _normalize_letter(
            item.get("correctOptionId") or item.get("answer") or item.get("correct")
        )
        if not ans and qnum in key_map:
            ans = key_map[qnum].get("answer")
        exp = _clean_text(str(item.get("explanation") or item.get("solution") or ""))
        if not exp and qnum in key_map:
            exp = key_map[qnum].get("explanation") or ""

        try:
            marks = int(item.get("marks") or default_marks or 1)
        except (TypeError, ValueError):
            marks = max(1, int(default_marks or 1))
        marks = max(1, min(20, marks))

        out.append(
            {
                "id": f"Q{len(out) + 1}",
                "number": qnum,
                "caseTitle": case_title,
                "caseStudy": case_study,
                "prompt": prompt,
                "options": options,
                "correctOptionId": ans if ans in VALID_LETTERS else "",
                "explanation": exp[:1200],
                "marks": marks,
            }
        )
    return out


async def parse_mcqs_with_ai(
    full_text: str,
    default_marks: int = 1,
) -> Optional[list[dict[str, Any]]]:
    """Use Groq structured JSON mode to extract MCQs + Answer Keys when GROQ_API_KEY is present."""
    api_key = (os.environ.get("GROQ_API_KEY") or "").strip()
    if not api_key or not full_text.strip():
        return None
    try:
        import httpx
    except Exception:
        return None

    body_text, key_map = _extract_answer_key_section(full_text)
    answer_tail = full_text[len(body_text) :].strip() if len(full_text) > len(body_text) else ""

    # Keep chunks <= 9,000 chars + max_tokens=1800 so each call stays well within Groq's 8,000 TPM budget
    max_chunk_chars = 9_000
    chunks: list[str] = []
    if len(body_text) <= max_chunk_chars:
        chunks.append(full_text[:11_500])
    else:
        paragraphs = body_text.split("\n\n")
        cur = ""
        for para in paragraphs:
            if len(cur) + len(para) + 2 > max_chunk_chars and cur:
                chunks.append(cur + ("\n\nANSWER KEY / SOLUTIONS:\n" + answer_tail[:3000] if answer_tail else ""))
                cur = para
            else:
                cur = f"{cur}\n\n{para}" if cur else para
        if cur:
            chunks.append(cur + ("\n\nANSWER KEY / SOLUTIONS:\n" + answer_tail[:3000] if answer_tail else ""))

    system_prompt = (
        "You extract CA Intermediate Daily MCQ questions and their official answers from PDF text. "
        "Return strict JSON with top-level key \"questions\" (an array). Each item MUST have:\n"
        "- \"number\": integer question number\n"
        "- \"caseTitle\": title of any shared Case Scenario / Case Study (e.g. \"Case Scenario 1\"), else \"\"\n"
        "- \"caseStudy\": full shared Case Scenario / Case Study passage text if this question is based on a case study above it, else \"\"\n"
        "- \"prompt\": exact individual question text\n"
        "- \"options\": array of 4 objects [{\"id\":\"A\",\"text\":\"...\"},{\"id\":\"B\",\"text\":\"...\"},{\"id\":\"C\",\"text\":\"...\"},{\"id\":\"D\",\"text\":\"...\"}]\n"
        "- \"correctOptionId\": \"A\", \"B\", \"C\", or \"D\" from the PDF's answer key/solution (or \"\" only if genuinely absent)\n"
        "- \"explanation\": brief explanation/reason from the PDF if present, else \"\"\n"
        "- \"marks\": integer marks (default " + str(max(1, int(default_marks or 1))) + ")\n"
        "Never invent questions that are not in the text, and preserve exact accounting/tax numbers and section references."
    )

    collected: list[Any] = []
    async with httpx.AsyncClient(timeout=45.0) as client:
        for chunk in chunks[:5]:
            parsed_chunk = None
            for model in GROQ_PARSE_MODELS:
                for use_json_mode in (True, False):
                    try:
                        payload: dict[str, Any] = {
                            "model": model,
                            "temperature": 0,
                            "max_tokens": 2000,
                            "messages": [
                                {"role": "system", "content": system_prompt},
                                {"role": "user", "content": chunk},
                            ],
                        }
                        if use_json_mode:
                            payload["response_format"] = {"type": "json_object"}
                        resp = await client.post(
                            "https://api.groq.com/openai/v1/chat/completions",
                            headers={"Authorization": f"Bearer {api_key}"},
                            json=payload,
                        )
                        if resp.status_code != 200:
                            continue
                        msg = (resp.json().get("choices") or [{}])[0].get("message") or {}
                        content = (msg.get("content") or msg.get("reasoning") or "").strip()
                        data = _extract_json_dict(content)
                        if isinstance(data, dict) and isinstance(data.get("questions"), list):
                            parsed_chunk = data["questions"]
                            break
                    except Exception as exc:
                        logger.warning("[live-quiz-pdf] Groq model %s skipped: %s", model, type(exc).__name__)
                if parsed_chunk is not None:
                    break
            if parsed_chunk:
                collected.extend(parsed_chunk)

    if not collected:
        return None
    normalized = _normalize_ai_questions(collected, default_marks=default_marks, fallback_key_map=key_map)
    return normalized or None


async def parse_scanned_pdf_with_vision(
    pdf_bytes: bytes,
    default_marks: int = 1,
) -> Optional[list[dict[str, Any]]]:
    """OCR + extract MCQs from scanned / image-based PDFs via PyMuPDF page rendering + Groq Vision."""
    api_key = (os.environ.get("GROQ_API_KEY") or "").strip()
    if not api_key or not pdf_bytes:
        return None

    try:
        import base64
        import httpx
        import pymupdf
    except Exception:
        return None

    page_data_urls: list[str] = []
    try:
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
            for page in list(doc)[:8]:
                pix = page.get_pixmap(dpi=130, colorspace=pymupdf.csRGB, alpha=False)
                jpg_bytes = pix.tobytes("jpeg", jpg_quality=72)
                b64 = base64.b64encode(jpg_bytes).decode("ascii")
                page_data_urls.append(f"data:image/jpeg;base64,{b64}")
    except Exception as exc:
        logger.warning("[live-quiz-pdf] Vision page render skipped: %s", type(exc).__name__)
        return None

    if not page_data_urls:
        return None

    prompt = (
        "Extract every multiple-choice question (A/B/C/D) and any Answer Key / Solutions shown on these PDF page(s). "
        "Return strict JSON ONLY with top-level key \"questions\" (an array). Each object MUST have: "
        "\"number\" (int), \"prompt\" (string), \"options\" ([{\"id\":\"A\",\"text\":\"...\"},{\"id\":\"B\",\"text\":\"...\"},{\"id\":\"C\",\"text\":\"...\"},{\"id\":\"D\",\"text\":\"...\"}]), "
        "\"correctOptionId\" (\"A\"|\"B\"|\"C\"|\"D\"|\"\"), \"explanation\" (string), and \"marks\" ("
        + str(max(1, int(default_marks or 1)))
        + ")."
    )

    # First inspect the last page if there are >=3 pages so we capture any end-of-PDF Answer Key table
    collected: list[Any] = []
    batches: list[list[str]] = []
    for i in range(0, len(page_data_urls), 2):
        batch = list(page_data_urls[i : i + 2])
        if len(page_data_urls) >= 3 and page_data_urls[-1] not in batch:
            batch.append(page_data_urls[-1])
        batches.append(batch)

    async with httpx.AsyncClient(timeout=55.0) as client:
        for batch in batches[:4]:
            content_blocks: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
            for url in batch:
                content_blocks.append({"type": "image_url", "image_url": {"url": url}})
            try:
                resp = await client.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}"},
                    json={
                        "model": GROQ_VISION_MODEL,
                        "temperature": 0,
                        "max_completion_tokens": 5000,
                        "messages": [{"role": "user", "content": content_blocks}],
                    },
                )
                if resp.status_code != 200:
                    continue
                raw_msg = resp.json()["choices"][0]["message"]["content"]
                parsed = _extract_json_dict(raw_msg)
                if isinstance(parsed, dict) and isinstance(parsed.get("questions"), list):
                    collected.extend(parsed["questions"])
            except Exception as exc:
                logger.warning("[live-quiz-pdf] Vision OCR batch skipped: %s", type(exc).__name__)

    if not collected:
        return None

    # Deduplicate by question number / prompt while preserving answer keys found on the key page
    deduped_by_prompt: dict[str, dict[str, Any]] = {}
    normalized = _normalize_ai_questions(collected, default_marks=default_marks)
    for q in normalized:
        key = re.sub(r"\W+", "", q["prompt"].lower())[:80]
        if key in deduped_by_prompt:
            prev = deduped_by_prompt[key]
            if not prev.get("correctOptionId") and q.get("correctOptionId"):
                prev["correctOptionId"] = q["correctOptionId"]
            if not prev.get("explanation") and q.get("explanation"):
                prev["explanation"] = q["explanation"]
        else:
            deduped_by_prompt[key] = q
    return list(deduped_by_prompt.values()) or None


_KEY_STRIP_TOKEN_RE = re.compile(
    r"(?i)(?:^|[\s,;|/])\s*(?:"
    r"(?:Q(?:uestion)?\s*(?:No\.?)?|Ans(?:wer)?|MCQ)\s*[\.\-\–\—\:\#]?\s*"
    r"|(?:[MCPTI])\s*[\-\–\—\.]\s*"
    r")?"
    r"(\d{1,3})\s*(?:[\.\)\:\-\–\—\=\|•→>]+\s*|\s+)"
    r"(?:Option\s*)?(?:\(([ABCD])\)|([ABCD])(?=$|[\s,;|/.\-\–\—\:\)\]]|\d{1,2}\s*$|\d{1,2}\b))"
)


def _looks_like_key_strip(text: str) -> bool:
    """Return True if text is just a compact answer-key list like ', 11-C, 12-C05' or 'M-1 (b) M-2 (a)'."""
    s = (text or "").strip()
    if not s:
        return True
    hits = list(_KEY_STRIP_TOKEN_RE.finditer(s))
    if not hits:
        return False
    # Strip matched key tokens and punctuation; if very little prose remains, it's a key strip
    remainder = _KEY_STRIP_TOKEN_RE.sub("", s)
    remainder = re.sub(r"[\s,;|/.\-\–\—\:\(\)\[\]•\d]+", "", remainder)
    return len(remainder) < 12


def _is_better_explanation(candidate: str, current: str) -> bool:
    cand = (candidate or "").strip()
    cur = (current or "").strip()
    if not cand or _looks_like_key_strip(cand):
        return False
    if not cur or _looks_like_key_strip(cur):
        return True
    return len(cand) > len(cur) + 10


def _clean_explanation_tail(raw_tail: str, matched_opt_text: str = "") -> str:
    """Strip echoed option text and 'Reason:'/'Explanation:' prefixes from an answer block."""
    rest = re.sub(r" {2,}", " ", (raw_tail or "")).strip()
    if not rest or _looks_like_key_strip(rest):
        return ""

    opt_clean = (matched_opt_text or "").strip()
    if opt_clean:
        esc = re.escape(opt_clean)
        stripped = re.sub(
            rf"(?is)^[\-\–\—\:\.\)•\s]*{esc}(?=$|\s*[\-\–\—\:\.\n\|•])[\-\–\—\:\.\)•\s]*",
            "",
            rest,
        ).strip()
        if stripped != rest:
            rest = stripped
        elif len(opt_clean) >= 15:
            # Handle PDF kerning differences (e.g. "themedical" vs "the medical" or glued "...to RBIAn individual...")
            compact_chars = re.sub(r"\s+", "", opt_clean)
            if 12 <= len(compact_chars) <= 260:
                flex_pat = r"\s*".join(re.escape(ch) for ch in compact_chars)
                m_flex = re.match(rf"(?is)^[\-\–\—\:\.\)•\s]*{flex_pat}[\-\–\—\:\.\)•\s]*(.*)$", rest)
                if m_flex is not None:
                    after = (m_flex.group(1) or "").strip()
                    if not after or not after[0].islower():
                        rest = after

    rest = re.sub(
        r"(?is)^(?:[^\n]{0,70}?\b(?:explanation|reason|solution|working\s*note|hint)\s*[:\-]\s*)",
        "",
        rest,
    ).strip()
    rest = re.sub(r"^[\-\–\—\:\.\)\|•]+\s*", "", rest).strip()
    if not rest or _looks_like_key_strip(rest):
        return ""
    return rest[:1500] if len(rest) >= 3 else ""


_SECTION_BANNER_STOP_RE = re.compile(
    r"^(?:(?:SUGGESTED\s+|DETAILED\s+)?(?:EXPLANATIONS?|SOLUTIONS?|ANSWERS?|WORKING\s*NOTES?|HINTS?)"
    r"|ANSWER\s*KEY|CASE\s*(?:SCENARIO|STUDY))\b",
    re.IGNORECASE,
)


def parse_answer_key_with_order(
    raw_text: str,
    existing_questions: Optional[list[dict[str, Any]]] = None,
    _skip_reprinted_mcqs: bool = False,
) -> tuple[dict[int, dict[str, str]], list[tuple[int, dict[str, str]]]]:
    """Extract ({question_number: {'answer': 'B', 'explanation': '...'}}, ordered_entries)
    from a dedicated Answer Key / Solutions PDF (or pasted answer text), preserving
    exact top-to-bottom PDF document order across multi-chapter answer keys."""
    cleaned = _clean_text(raw_text)
    if not cleaned:
        return {}, []

    key_map: dict[int, dict[str, str]] = {}
    positioned_entries: list[tuple[tuple[int, int], int, dict[str, str]]] = []
    seq_counter = 0

    questions_by_num: dict[int, dict[str, Any]] = {}
    questions_by_run_num: list[dict[int, dict[str, Any]]] = []
    if existing_questions:
        _, q_coords = _build_question_chapter_runs(existing_questions)
        for idx, q in enumerate(existing_questions, start=1):
            r_idx, qnum = q_coords[idx - 1]
            while len(questions_by_run_num) <= r_idx:
                questions_by_run_num.append({})
            questions_by_run_num[r_idx].setdefault(qnum, q)
            questions_by_num.setdefault(qnum, q)
            questions_by_num.setdefault(idx, q)

    def _candidate_q_refs(qnum: int, preferred_run: int = 0) -> list[dict[str, Any]]:
        refs: list[dict[str, Any]] = []
        seen_ids: set[int] = set()
        if 0 <= preferred_run < len(questions_by_run_num):
            q_pref = questions_by_run_num[preferred_run].get(qnum)
            if q_pref is not None:
                refs.append(q_pref)
                seen_ids.add(id(q_pref))
        for r_map in questions_by_run_num:
            q_cand = r_map.get(qnum)
            if q_cand is not None and id(q_cand) not in seen_ids:
                refs.append(q_cand)
                seen_ids.add(id(q_cand))
        q_flat = questions_by_num.get(qnum)
        if q_flat is not None and id(q_flat) not in seen_ids:
            refs.append(q_flat)
        return refs

    def _matched_opt_text_for(qnum: int, ans_letter: Optional[str], preferred_run: int, raw_tail: str = "") -> str:
        if not ans_letter:
            return ""
        cands = _candidate_q_refs(qnum, preferred_run)
        if not cands:
            return ""
        best_opt_txt = ""
        tail_compact = re.sub(r"\s+", "", (raw_tail or "").lower())
        for q_ref in cands:
            for o in q_ref.get("options") or []:
                if o.get("id") == ans_letter:
                    otxt = str(o.get("text") or "").strip()
                    if not best_opt_txt:
                        best_opt_txt = otxt
                    ocomp = re.sub(r"\s+", "", otxt.lower())
                    if ocomp and tail_compact.startswith(ocomp):
                        return otxt
        return best_opt_txt

    def _record_hit(
        qnum: int,
        ans: Optional[str],
        exp: str = "",
        record_order: bool = False,
        line_pos: int = 0,
    ) -> None:
        nonlocal seq_counter
        if not (1 <= qnum <= 300):
            return
        norm_ans = _normalize_letter(ans) if ans else None
        clean_exp = exp.strip()[:1500] if exp and not _looks_like_key_strip(exp) else ""
        if not norm_ans and not clean_exp:
            return
        entry = key_map.setdefault(qnum, {})
        if norm_ans and not entry.get("answer"):
            entry["answer"] = norm_ans
        if clean_exp and _is_better_explanation(clean_exp, entry.get("explanation") or ""):
            entry["explanation"] = clean_exp
        if record_order and (norm_ans or clean_exp):
            seq_counter += 1
            positioned_entries.append(
                (
                    (max(0, int(line_pos)), seq_counter),
                    qnum,
                    {"answer": norm_ans or "", "explanation": clean_exp},
                )
            )

    raw_lines = cleaned.splitlines()

    # Step 1: If the Answer PDF reprints full 4-option MCQs with inline/trailing keys
    if not _skip_reprinted_mcqs:
        reprinted_mcqs = parse_mcqs_from_text(cleaned)
        search_from_line = 0
        for idx, rq in enumerate(reprinted_mcqs, start=1):
            qnum = int(rq.get("number") or idx)
            prompt_snip = (rq.get("prompt") or "")[:32].strip()
            found_ln = idx - 1
            if prompt_snip:
                for l_i in range(search_from_line, len(raw_lines)):
                    if prompt_snip[:20].lower() in raw_lines[l_i].lower():
                        found_ln = l_i
                        search_from_line = l_i
                        break
            _record_hit(
                qnum,
                rq.get("correctOptionId"),
                rq.get("explanation") or "",
                record_order=bool(rq.get("correctOptionId")),
                line_pos=found_ln,
            )

    # Step 2: Detect and strip compact multi-key summary lines FIRST (e.g. "10-B, 11-C, 12-C05",
    # "M-1 (b) M-2 (a)", "1. A, 2. B, 3. C", "1   A   2   B", or bare single-key lines "M-1 | (b)")
    # so they never pollute explanations or swallow subsequent answers.
    prose_indexed_lines: list[tuple[int, str]] = []
    bare_single_key_re = re.compile(
        r"^\s*(?:"
        r"(?:Q(?:uestion)?\s*(?:No\.?)?|Ans(?:wer)?|MCQ)\s*[\.\-\–\—\:\#]?\s*"
        r"|(?:[MCPTI])\s*[\-\–\—\.]\s*"
        r")?"
        r"(\d{1,3})\s*(?:[\.\)\:\-\–\—\=\|•→>]+\s*|\s+)"
        r"(?:Option\s*)?\(?([ABCDabcd])\)?(?:0?\d{1,2})?\s*$"
    )
    option_line_re = re.compile(r"^\s*(?:\([ABCDabcd]\)|[ABCDabcd][\.\)])\s+\S")
    next_item_or_banner_re = re.compile(
        r"^\s*(?:"
        r"(?:Q(?:uestion)?\.?|Ans(?:wer)?\.?|Sol(?:ution)?\.?|MCQ\.?)\s*(?:No\.?)?\s*[\.\-\–\—\:\#]?\s*\(?\d{1,3}\)?\b"
        r"|(?:[MCPTI])\s*[\-\–\—\.]\s*\d{1,3}\b"
        r"|\(\d{1,3}\)"
        r"|\d{1,3}\s*(?:[\.\)\:\-\–\—\=\|•]|\(?[ABCDabcd]\)?(?:\s|$))"
        r"|(?:(?:SUGGESTED\s+|DETAILED\s+)?(?:EXPLANATIONS?|SOLUTIONS?|ANSWERS?)|ANSWER\s*KEY)\b"
        r")",
        re.IGNORECASE,
    )

    for idx_raw, ln in enumerate(raw_lines):
        if option_line_re.match(ln):
            prose_indexed_lines.append((idx_raw, ln))
            continue
        m_single = bare_single_key_re.match(ln)
        if m_single:
            # Peek at the next non-empty line: if prose explanation follows on the next line
            # (e.g. "M-12 • (d)\nClosing stock = ..."), keep this header line for Step 4!
            nxt_ne = ""
            for k_idx in range(idx_raw + 1, len(raw_lines)):
                if raw_lines[k_idx].strip():
                    nxt_ne = raw_lines[k_idx].strip()
                    break
            if not nxt_ne or next_item_or_banner_re.match(nxt_ne):
                _record_hit(
                    int(m_single.group(1)),
                    m_single.group(2),
                    "",
                    record_order=True,
                    line_pos=idx_raw,
                )
                continue
        pair_hits = list(_KEY_STRIP_TOKEN_RE.finditer(ln))
        if len(pair_hits) >= 2 and _looks_like_key_strip(ln):
            for pm in pair_hits:
                ans_ltr = pm.group(2) or pm.group(3)
                _record_hit(int(pm.group(1)), ans_ltr, "", record_order=True, line_pos=idx_raw)
            continue
        prose_indexed_lines.append((idx_raw, ln))

    # Step 3: Vertical PyMuPDF table cells where Q.No ("1", "Q. No. 11", "M-1"), Answer Letter ("(b)"),
    # and optional Explanation sit on consecutive lines:
    consumed_vert: set[int] = set()
    vert_run_idx = 0
    vert_seen: set[int] = set()
    vert_prev_q = 0
    i_ln = 0
    while i_ln < len(prose_indexed_lines) - 1:
        orig_ln_idx, ln_cur_raw = prose_indexed_lines[i_ln]
        ln_cur = ln_cur_raw.strip()
        m_q = re.match(
            r"^(?:"
            r"(?:Q(?:uestion)?\.?\s*(?:No\.?)?|MCQ\.?)\s*[\.\-\–\—\:\#]?\s*"
            r"|(?:[MCPTI])\s*[\-\–\—\.]\s*"
            r")?(\d{1,3})\s*[\.\)]?$",
            ln_cur,
            re.I,
        )
        if m_q:
            qnum_v = int(m_q.group(1))
            ln_nxt = prose_indexed_lines[i_ln + 1][1].strip()
            m_a = re.match(
                r"^(?:Option\s*|Ans(?:wer)?\s*[:\-]?\s*)?\(?([ABCDabcd])\)?(?:\s*[\-\:\.\|•]\s*(.*))?$",
                ln_nxt,
                re.I,
            )
            if m_a and 1 <= qnum_v <= 300:
                if _is_chapter_restart(qnum_v, vert_prev_q, vert_seen):
                    vert_run_idx += 1
                    vert_seen = set()
                vert_seen.add(qnum_v)
                vert_prev_q = qnum_v

                ans_v = m_a.group(1).upper()
                exp_parts: list[str] = []
                if m_a.group(2):
                    exp_parts.append(m_a.group(2).strip())
                consumed_vert.add(i_ln)
                consumed_vert.add(i_ln + 1)
                j_ln = i_ln + 2
                while j_ln < len(prose_indexed_lines):
                    peek = prose_indexed_lines[j_ln][1].strip()
                    if not peek:
                        j_ln += 1
                        continue
                    # Stop if section banner or next question number / series code starts
                    if _SECTION_BANNER_STOP_RE.match(peek) or re.match(
                        r"^(?:"
                        r"(?:Q(?:uestion)?\.?|Ans(?:wer)?\.?|Sol(?:ution)?\.?|MCQ\.?)\s*(?:No\.?)?\s*[\.\-\–\—\:\#]?\s*\d{1,3}\b"
                        r"|(?:[MCPTI])\s*[\-\–\—\.]\s*\d{1,3}\b"
                        r"|\(\d{1,3}\)"
                        r"|\d{1,3}\s*(?:[\.\)\:\-\–\—\|•]|$)"
                        r")",
                        peek,
                        re.I,
                    ):
                        break
                    exp_parts.append(peek)
                    consumed_vert.add(j_ln)
                    j_ln += 1
                joined_v_exp = " ".join(exp_parts)
                opt_txt = _matched_opt_text_for(qnum_v, ans_v, vert_run_idx, joined_v_exp)
                cleaned_v_exp = _clean_explanation_tail(joined_v_exp, opt_txt)
                _record_hit(
                    qnum_v,
                    ans_v,
                    cleaned_v_exp,
                    record_order=True,
                    line_pos=orig_ln_idx,
                )
                i_ln = j_ln
                continue
        i_ln += 1

    remaining_indexed = [
        pair for idx_l, pair in enumerate(prose_indexed_lines) if idx_l not in consumed_vert
    ]
    remaining_prose = "\n".join(ln for _, ln in remaining_indexed)

    rem_line_offsets: list[tuple[int, int]] = []
    running_off = 0
    for orig_l, ln_txt in remaining_indexed:
        rem_line_offsets.append((running_off, orig_l))
        running_off += len(ln_txt) + 1

    def _orig_line_for_offset(char_off: int) -> int:
        if not rem_line_offsets:
            return 0
        lo, hi = 0, len(rem_line_offsets) - 1
        ans_ln = rem_line_offsets[0][1]
        while lo <= hi:
            mid = (lo + hi) // 2
            if rem_line_offsets[mid][0] <= char_off:
                ans_ln = rem_line_offsets[mid][1]
                lo = mid + 1
            else:
                hi = mid - 1
        return ans_ln

    # Step 4: Detailed numbered Answer / Solution blocks
    # Supports: Q1, Q.1, Q-1, Q. No. 1, Question No. 11, Ans 11, Answer to Q.11, Solution 11, MCQ 11,
    # M-1 • (b), C-1 - (a), P-1: (d), (11), 11., 11), 11 -, 11 |, 11(C), and "11   C   Explanation..."
    block_split_re = re.compile(
        r"(?m)(?=^[ \t]*(?:"
        r"(?:Q(?:uestion)?\.?|Ans(?:wer)?\.?(?:\s*to\s*Q(?:uestion)?\.?)?|Sol(?:ution)?\.?|MCQ\.?)\s*(?:No\.?)?\s*[\.\-\–\—\:\#]?\s*\(?\d{1,3}\)?\b"
        r"|(?:[MCPTI])\s*[\-\–\—\.]\s*\d{1,3}\b"
        r"|\(\d{1,3}\)[ \t]*\S"
        r"|\d{1,3}[ \t]*(?:[\.\)\:\-\–\—\|•]|\([ABCDabcd]\))"
        r"|\d{1,3}[ \t]+(?:Option[ \t]*)?\(?[ABCDabcd]\)?(?=$|[ \t\.\,\;\:\-\–\—\|•])"
        r"))"
    )
    block_spans: list[tuple[int, str]] = []
    if remaining_prose.strip():
        starts = [m.start() for m in block_split_re.finditer(remaining_prose)]
        if not starts:
            block_spans.append((0, remaining_prose))
        else:
            if starts[0] > 0:
                block_spans.append((0, remaining_prose[: starts[0]]))
            for s_i, st in enumerate(starts):
                en = starts[s_i + 1] if s_i + 1 < len(starts) else len(remaining_prose)
                block_spans.append((st, remaining_prose[st:en]))

    has_four_options_re = re.compile(
        r"(?is)(?:^|\n|\s{2,})(?:\(A\)|A[\.\)])\s*.+?(?:\(B\)|B[\.\)])\s*.+?(?:\(C\)|C[\.\)])\s*",
    )

    step4_run_idx = 0
    step4_seen: set[int] = set()
    step4_prev_q = 0

    for blk_char_off, raw_blk in block_spans:
        blk = raw_blk.strip()
        if not blk:
            continue
        hdr_m = re.match(
            r"(?is)^(?:"
            r"(?:Q(?:uestion)?\.?|Ans(?:wer)?\.?(?:\s*to\s*Q(?:uestion)?\.?)?|Sol(?:ution)?\.?|MCQ\.?)\s*(?:No\.?)?\s*[\.\-\–\—\:\#]?\s*\(?(\d{1,3})\)?[ \t]*[\.\)\:\-\–\—\|•]?"
            r"|(?:[MCPTI])\s*[\-\–\—\.]\s*(\d{1,3})[ \t]*[\.\)\:\-\–\—\|•]?"
            r"|\((\d{1,3})\)[ \t]*[\.\:\-\–\—\|•]?"
            r"|(\d{1,3})[ \t]*(?:[\.\)\:\-\–\—\|•]+|[ \t]+|(?=\([ABCDabcd]\)))"
            r")(.*)$",
            blk,
        )
        if not hdr_m:
            continue
        qnum = int(hdr_m.group(1) or hdr_m.group(2) or hdr_m.group(3) or hdr_m.group(4))
        if not (1 <= qnum <= 300):
            continue
        if _is_chapter_restart(qnum, step4_prev_q, step4_seen):
            step4_run_idx += 1
            step4_seen = set()
        step4_seen.add(qnum)
        step4_prev_q = qnum

        blk_orig_line = _orig_line_for_offset(blk_char_off)
        body = (hdr_m.group(5) or "").strip()
        is_full_q_block = bool(has_four_options_re.search(body))

        found_ans: Optional[str] = None
        found_exp = ""

        # 4a. Immediate answer letter right after the question number
        if not is_full_q_block:
            direct_m = re.match(
                r"(?is)^(?:is\s+|[:\-\=\–\—\|•]+\s*)?(?:option\s*)?(?:\(([ABCD])\)|([ABCD])(?=$|[\s\.\,\;\:\-\–\—\|•\)]|\d{1,2}\s*$))(?:[\)\.\:\-\–\—\|•\s]*)(.*)$",
                body,
            )
            if direct_m:
                found_ans = _normalize_letter(direct_m.group(1) or direct_m.group(2))
                trailing = direct_m.group(3) or ""
                if re.match(r"^0?\d{1,2}\s*$", trailing):
                    trailing = ""
                opt_txt = _matched_opt_text_for(qnum, found_ans, step4_run_idx, trailing)
                found_exp = _clean_explanation_tail(trailing, opt_txt)

        # 4b. Explicit "Answer: (B)" / "Correct Option: C" / "Ans:(C)Release..."
        if not found_ans:
            explicit_m = re.search(
                r"(?is)\b(?:correct\s*(?:answer|option|choice)|ans(?:wer)?|key)\s*(?:is)?\s*[:\-\=\–\—•]?\s*(?:option\s*)?(?:\(([ABCD])\)|([ABCD])(?=$|[\s\.\,\;\:\-\–\—\|•\)]))(?:[\)\.\:\-\–\—\|•]*)(.*)$",
                body,
            )
            if explicit_m:
                found_ans = _normalize_letter(explicit_m.group(1) or explicit_m.group(2))
                trailing = explicit_m.group(3) or ""
                opt_txt = _matched_opt_text_for(qnum, found_ans, step4_run_idx, trailing)
                found_exp = _clean_explanation_tail(trailing, opt_txt)

        # 4c. Alphanumeric-fuzzy option-text fallback across chapter-aware q_ref candidates
        if not found_ans and not is_full_q_block:
            cands = _candidate_q_refs(qnum, step4_run_idx)
            alnum_body = re.sub(r"[^a-z0-9]+", "", body.lower())
            alnum_body_stripped = re.sub(r"^(?:correctanswer|correctoption|answer|ans|option)", "", alnum_body)
            for q_ref in cands:
                matched_letters: list[tuple[str, str]] = []
                for o in q_ref.get("options") or []:
                    otxt = str(o.get("text") or "").strip()
                    alnum_opt = re.sub(r"[^a-z0-9]+", "", otxt.lower())
                    if len(alnum_opt) >= 4 and (
                        alnum_body.startswith(alnum_opt) or alnum_body_stripped.startswith(alnum_opt)
                    ):
                        matched_letters.append((str(o.get("id") or ""), otxt))
                if len(matched_letters) > 1:
                    matched_letters.sort(key=lambda pair: len(pair[1]), reverse=True)
                    if len(re.sub(r"[^a-z0-9]+", "", matched_letters[0][1].lower())) > len(
                        re.sub(r"[^a-z0-9]+", "", matched_letters[1][1].lower())
                    ):
                        matched_letters = [matched_letters[0]]
                if len(matched_letters) == 1 and matched_letters[0][0] in VALID_LETTERS:
                    found_ans, m_txt = matched_letters[0]
                    found_exp = _clean_explanation_tail(body, m_txt)
                    break

        # Standalone Reason/Explanation line if found_exp is still empty
        if not found_exp:
            exp_line_m = re.search(
                r"(?im)^\s*(?:explanation|reason|solution|working\s*note|hint)\s*[:\-]\s*(.+)$",
                body,
                re.DOTALL,
            )
            if exp_line_m:
                cand_exp = exp_line_m.group(1).strip()
                if not _looks_like_key_strip(cand_exp):
                    found_exp = cand_exp[:1500]
            elif not is_full_q_block and qnum in key_map and key_map[qnum].get("answer") and not found_ans:
                # The answer letter was in a preceding Quick Key strip, and this numbered block has the prose explanation!
                known_ans = key_map[qnum]["answer"]
                opt_txt = _matched_opt_text_for(qnum, known_ans, step4_run_idx, body)
                found_exp = _clean_explanation_tail(body, opt_txt)

        if found_ans or found_exp:
            _record_hit(
                qnum,
                found_ans,
                found_exp,
                record_order=True,
                line_pos=blk_orig_line,
            )

    # Step 5: Final pass for any remaining inline pairs across non-option lines
    non_option_target = "\n".join(ln for ln in raw_lines if not option_line_re.match(ln))
    for pm in _KEY_STRIP_TOKEN_RE.finditer(non_option_target):
        qnum_p = int(pm.group(1))
        ans_p = pm.group(2) or pm.group(3)
        _record_hit(qnum_p, ans_p, "", record_order=False)

    positioned_entries.sort(key=lambda item: item[0])
    ordered_entries: list[tuple[int, dict[str, str]]] = [
        (qnum_o, payload_o) for _, qnum_o, payload_o in positioned_entries
    ]
    return key_map, ordered_entries


def parse_answer_key_from_text(
    raw_text: str,
    existing_questions: Optional[list[dict[str, Any]]] = None,
) -> dict[int, dict[str, str]]:
    """Extract {question_number: {'answer': 'A'|'B'|'C'|'D', 'explanation': '...'}}."""
    key_map, _ = parse_answer_key_with_order(raw_text, existing_questions=existing_questions)
    return key_map


async def match_answer_key_with_ai(
    answer_text: str,
    existing_questions: list[dict[str, Any]],
    already_matched: Optional[dict[int, dict[str, str]]] = None,
    key_by_global_index: bool = False,
) -> dict[int, dict[str, str]]:
    """Use Groq models within the 8,000 TPM budget to match missing Answer Keys / Explanations."""
    api_key = (os.environ.get("GROQ_API_KEY") or "").strip()
    if not api_key or not answer_text.strip() or not existing_questions:
        return {}
    try:
        import httpx
    except Exception:
        return {}

    matched_ref = already_matched or {}
    # Prioritize questions still missing an answer or explanation so prompts stay small & well under 8,000 TPM
    target_items: list[tuple[int, int, dict[str, Any]]] = []
    for idx, q in enumerate(existing_questions, start=1):
        qnum = int(q.get("number") or idx) if str(q.get("number") or "").isdigit() else idx
        cur = matched_ref.get(idx) if key_by_global_index else (matched_ref.get(qnum) or matched_ref.get(idx) or {})
        if not cur or not cur.get("answer") or not cur.get("explanation"):
            target_items.append((idx, qnum, q))
    if not target_items:
        return {}

    system_prompt = (
        "You are an expert CA / ICAI exam evaluator. Match each MCQ question below to its correct option "
        "letter (A, B, C, or D) and concise explanation/solution from the Separate Answer Key / Solutions PDF text. "
        "Even if the Answer PDF states only the answer phrase or uses case-scenario / multi-chapter sub-numbering, match by content. "
        "Return strict JSON ONLY: "
        "{\"answers\": [{\"index\": 1, \"number\": 1, \"correctOptionId\": \"B\", \"explanation\": \"...\"}]}"
    )

    out_map: dict[int, dict[str, str]] = {}
    ans_clip = answer_text[:10_000]

    async with httpx.AsyncClient(timeout=45.0) as client:
        for batch_start in range(0, len(target_items), 15):
            batch = target_items[batch_start : batch_start + 15]
            q_lines = []
            for idx, qnum, q in batch:
                opts_str = " | ".join(
                    f"({o.get('id')}): {str(o.get('text') or '')[:95]}" for o in (q.get("options") or [])
                )
                q_lines.append(f"Index {idx} (Q.{qnum}): {str(q.get('prompt') or '')[:180]} -> {opts_str}")

            user_prompt = (
                "QUESTIONS TO MATCH:\n"
                + "\n".join(q_lines)
                + "\n\nANSWER KEY / SOLUTIONS PDF TEXT:\n"
                + ans_clip
            )
            batch_resolved = False
            for model in GROQ_PARSE_MODELS:
                for use_json_mode in (True, False):
                    try:
                        payload: dict[str, Any] = {
                            "model": model,
                            "temperature": 0,
                            "max_tokens": 1800,
                            "messages": [
                                {"role": "system", "content": system_prompt},
                                {"role": "user", "content": user_prompt},
                            ],
                        }
                        if use_json_mode:
                            payload["response_format"] = {"type": "json_object"}
                        resp = await client.post(
                            "https://api.groq.com/openai/v1/chat/completions",
                            headers={"Authorization": f"Bearer {api_key}"},
                            json=payload,
                        )
                        if resp.status_code != 200:
                            continue
                        msg = (resp.json().get("choices") or [{}])[0].get("message") or {}
                        raw_txt = (msg.get("content") or msg.get("reasoning") or "").strip()
                        data = _extract_json_dict(raw_txt)
                        items = data.get("answers") if isinstance(data, dict) else None
                        if isinstance(items, list) and items:
                            fields_to_store = ("index",) if key_by_global_index else ("index", "number")
                            for item in items:
                                if not isinstance(item, dict):
                                    continue
                                ans = _normalize_letter(
                                    item.get("correctOptionId") or item.get("answer")
                                )
                                exp = _clean_text(str(item.get("explanation") or item.get("solution") or ""))[:1500]
                                for key_field in fields_to_store:
                                    raw_n = item.get(key_field)
                                    if raw_n is not None and str(raw_n).isdigit():
                                        n = int(raw_n)
                                        if ans or exp:
                                            entry = out_map.setdefault(n, {})
                                            if ans and not entry.get("answer"):
                                                entry["answer"] = ans
                                            if exp and _is_better_explanation(exp, entry.get("explanation") or ""):
                                                entry["explanation"] = exp
                            batch_resolved = True
                            break
                    except Exception as exc:
                        logger.warning("[live-quiz-pdf] AI answer match %s skipped: %s", model, type(exc).__name__)
                if batch_resolved:
                    break
    return out_map


async def parse_scanned_answer_pdf_with_vision(
    answer_pdf_bytes: bytes,
    existing_questions: list[dict[str, Any]],
) -> dict[int, dict[str, str]]:
    """OCR + match a scanned/image Answer Key PDF against existing questions via Groq Vision."""
    api_key = (os.environ.get("GROQ_API_KEY") or "").strip()
    if not api_key or not answer_pdf_bytes:
        return {}
    try:
        import base64
        import httpx
        import pymupdf
    except Exception:
        return {}

    page_urls: list[str] = []
    try:
        with pymupdf.open(stream=answer_pdf_bytes, filetype="pdf") as doc:
            for page in list(doc)[:6]:
                pix = page.get_pixmap(dpi=130, colorspace=pymupdf.csRGB, alpha=False)
                b64 = base64.b64encode(pix.tobytes("jpeg", jpg_quality=72)).decode("ascii")
                page_urls.append(f"data:image/jpeg;base64,{b64}")
    except Exception:
        return {}

    if not page_urls:
        return {}

    q_brief = "\n".join(
        f"Q{idx}: {str(q.get('prompt') or '')[:140]} | "
        + " / ".join(f"{o.get('id')}={str(o.get('text') or '')[:60]}" for o in (q.get("options") or []))
        for idx, q in enumerate(existing_questions[:40], start=1)
    )
    prompt = (
        "Read the Answer Key / Solutions shown in these PDF page images and match each question to A, B, C, or D "
        "plus any explanation/reason. Return strict JSON ONLY: "
        "{\"answers\": [{\"number\": 1, \"correctOptionId\": \"B\", \"explanation\": \"...\"}]}.\n\n"
        f"QUESTIONS:\n{q_brief}"
    )

    out_map: dict[int, dict[str, str]] = {}
    async with httpx.AsyncClient(timeout=55.0) as client:
        for i in range(0, len(page_urls), 2):
            content_blocks: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
            for u in page_urls[i : i + 2]:
                content_blocks.append({"type": "image_url", "image_url": {"url": u}})
            try:
                resp = await client.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}"},
                    json={
                        "model": GROQ_VISION_MODEL,
                        "temperature": 0,
                        "max_tokens": 2000,
                        "messages": [{"role": "user", "content": content_blocks}],
                    },
                )
                if resp.status_code != 200:
                    continue
                msg = (resp.json().get("choices") or [{}])[0].get("message") or {}
                raw_txt = (msg.get("content") or msg.get("reasoning") or "").strip()
                parsed = _extract_json_dict(raw_txt)
                items = parsed.get("answers") if isinstance(parsed, dict) else None
                if isinstance(items, list):
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        raw_n = item.get("number") or item.get("index")
                        ans = _normalize_letter(item.get("correctOptionId") or item.get("answer"))
                        exp = _clean_text(str(item.get("explanation") or ""))[:1500]
                        if raw_n is not None and str(raw_n).isdigit() and (ans or exp):
                            entry = out_map.setdefault(int(raw_n), {})
                            if ans:
                                entry["answer"] = ans
                            if exp and not _looks_like_key_strip(exp):
                                entry["explanation"] = exp
            except Exception as exc:
                logger.warning("[live-quiz-pdf] Vision answer OCR skipped: %s", type(exc).__name__)
    return out_map


async def apply_answer_key_pdf_to_questions(
    *,
    existing_questions: list[dict[str, Any]],
    answer_pdf_bytes: Optional[bytes] = None,
    answer_raw_text: Optional[str] = None,
) -> dict[str, Any]:
    """Parse a separate Answer Key / Solutions PDF (or text) and merge keys + explanations
    into an already-extracted list of MCQ questions."""
    warnings: list[str] = []
    answer_page_count = 0
    combined_ans_text = ""

    if answer_pdf_bytes:
        pages, pdf_warnings = extract_pdf_pages_text(answer_pdf_bytes)
        warnings.extend(pdf_warnings)
        answer_page_count = len(pages)
        combined_ans_text = "\n\n".join(p for p in pages if p and p.strip())

    if answer_raw_text and answer_raw_text.strip():
        combined_ans_text = (combined_ans_text + "\n\n" + answer_raw_text.strip()).strip()

    cleaned_ans = _clean_text(combined_ans_text)
    method = "deterministic"
    key_map: dict[int, dict[str, str]] = {}
    ordered_entries: list[tuple[int, dict[str, str]]] = []

    q_runs, q_run_coords = _build_question_chapter_runs(existing_questions)
    qnums_list = [qnum for _, qnum in q_run_coords]
    has_duplicate_qnums = len(q_runs) > 1 or (len(set(qnums_list)) < len(qnums_list))
    ans_runs: list[dict[int, dict[str, str]]] = []
    ai_global_map: dict[int, dict[str, str]] = {}

    def _resolve_hit_for_question(idx_1based: int) -> dict[str, str]:
        r_idx, qnum = q_run_coords[idx_1based - 1]
        # 1. Multi-chapter Questions + Multi-chapter Answer PDF: pair (chapter_run_idx, qnum)
        if len(q_runs) > 1 and len(ans_runs) > 1:
            hit = (ans_runs[r_idx].get(qnum) if r_idx < len(ans_runs) else None) or {}
            if hit.get("answer"):
                return hit
            # Positional fallback if exact total count matches across runs
            if (
                len(ordered_entries) == len(existing_questions)
                and [n for n, _ in ordered_entries] == qnums_list
            ):
                return ordered_entries[idx_1based - 1][1]
        # 2. Multi-chapter Questions + single sequential 1..N Answer PDF
        elif has_duplicate_qnums:
            if len(ans_runs) == 1:
                if r_idx == 0 and len(ans_runs[0]) <= len(q_runs[0]) and qnum in ans_runs[0]:
                    return ans_runs[0][qnum]
                seq_hit = ans_runs[0].get(idx_1based) or key_map.get(idx_1based) or {}
                if seq_hit.get("answer"):
                    return seq_hit
            else:
                seq_hit = key_map.get(idx_1based) or {}
                if seq_hit.get("answer"):
                    return seq_hit
        # 3. Single sequential 1..N Questions + Multi-chapter restarted Answer PDF
        elif len(q_runs) == 1 and len(ans_runs) > 1:
            flat_ans = [r[k] for r in ans_runs for k in sorted(r.keys()) if r[k].get("answer")]
            if len(flat_ans) == len(existing_questions):
                return flat_ans[idx_1based - 1]
            hit = ans_runs[0].get(qnum) or key_map.get(qnum) or key_map.get(idx_1based) or {}
            if hit.get("answer"):
                return hit
        # 4. Standard single-chapter Questions + single-chapter Answer PDF
        else:
            hit = (
                (ans_runs[0].get(qnum) if ans_runs else None)
                or key_map.get(qnum)
                or key_map.get(idx_1based)
                or {}
            )
            if hit.get("answer"):
                return hit
        # 5. AI global-index fallback (collision-free across chapters)
        if idx_1based in ai_global_map:
            return ai_global_map[idx_1based]
        if not has_duplicate_qnums:
            return key_map.get(qnum) or key_map.get(idx_1based) or {}
        return {}

    if len(cleaned_ans) >= 3:
        key_map, ordered_entries = parse_answer_key_with_order(
            cleaned_ans, existing_questions=existing_questions
        )
        ans_runs = _build_answer_chapter_runs(
            ordered_entries, expected_run_count=max(1, len(q_runs))
        )
        # Check if any question still needs an answer so AI is only called when gaps exist
        already_by_global: dict[int, dict[str, str]] = {}
        need_ai = False
        for idx in range(1, len(existing_questions) + 1):
            resolved = _resolve_hit_for_question(idx)
            if resolved and resolved.get("answer"):
                already_by_global[idx] = dict(resolved)
            else:
                need_ai = True
        if need_ai and existing_questions:
            ai_map = await match_answer_key_with_ai(
                cleaned_ans,
                existing_questions,
                already_matched=already_by_global if has_duplicate_qnums else key_map,
                key_by_global_index=has_duplicate_qnums,
            )
            if ai_map:
                method = "deterministic+ai" if (key_map or ordered_entries) else "ai"
                if has_duplicate_qnums:
                    ai_global_map = ai_map
                else:
                    for qnum, val in ai_map.items():
                        entry = key_map.setdefault(qnum, {})
                        if val.get("answer") and not entry.get("answer"):
                            entry["answer"] = val["answer"]
                        if val.get("explanation") and _is_better_explanation(
                            val["explanation"], entry.get("explanation") or ""
                        ):
                            entry["explanation"] = val["explanation"]
    elif answer_pdf_bytes:
        vision_map = await parse_scanned_answer_pdf_with_vision(answer_pdf_bytes, existing_questions)
        if vision_map:
            key_map = vision_map
            if has_duplicate_qnums:
                ai_global_map = vision_map
            method = "vision_ocr"
            warnings.append("Extracted Answer Key from scanned/image PDF via Vision OCR — please verify keys below.")

    if not key_map and not ordered_entries and not ai_global_map and len(cleaned_ans) < 3:
        return {
            "ok": False,
            "answerPageCount": answer_page_count,
            "extractionMethod": "none",
            "questionCount": len(existing_questions),
            "matchedAnswerCount": 0,
            "missingAnswerKeyCount": sum(
                1 for q in existing_questions if q.get("correctOptionId") not in VALID_LETTERS
            ),
            "missingAnswerCount": sum(
                1 for q in existing_questions if q.get("correctOptionId") not in VALID_LETTERS
            ),
            "questions": existing_questions,
            "warnings": warnings + [
                "Could not extract readable answers from the Answer PDF. Please upload a text-selectable PDF, paste the answer key, or click A/B/C/D manually."
            ],
        }

    updated_questions: list[dict[str, Any]] = []
    matched_count = 0
    missing_count = 0

    for idx, orig_q in enumerate(existing_questions, start=1):
        q = dict(orig_q)
        hit = _resolve_hit_for_question(idx)

        ans = _normalize_letter(hit.get("answer"))
        exp = (hit.get("explanation") or "").strip()

        if ans in VALID_LETTERS:
            q["correctOptionId"] = ans
            matched_count += 1
        elif q.get("correctOptionId") not in VALID_LETTERS:
            q["correctOptionId"] = ""

        if exp and not _looks_like_key_strip(exp):
            q["explanation"] = exp[:1500]
        elif _looks_like_key_strip(str(q.get("explanation") or "")):
            q["explanation"] = ""

        q["id"] = f"Q{idx}"
        if q.get("correctOptionId") not in VALID_LETTERS:
            missing_count += 1
        updated_questions.append(q)

    if matched_count == 0:
        warnings.append(
            "No matching question numbers (1, 2, 3...) were detected in the Answer PDF — please check numbering or click A/B/C/D below."
        )
    elif missing_count > 0:
        warnings.append(
            f"Matched {matched_count}/{len(updated_questions)} answers from Answer PDF — {missing_count} question(s) still need A/B/C/D selected below."
        )

    return {
        "ok": matched_count > 0,
        "answerPageCount": answer_page_count,
        "extractionMethod": method,
        "questionCount": len(updated_questions),
        "matchedAnswerCount": matched_count,
        "missingAnswerKeyCount": missing_count,
        "missingAnswerCount": missing_count,
        "questions": updated_questions,
        "warnings": warnings,
    }


def _format_inr_amount(val: float, decimals: int = 0) -> str:
    """Format a positive number using Indian comma grouping (e.g. 1,31,700 or 23,437.50)."""
    if decimals > 0:
        s = f"{val:.{decimals}f}"
        int_part, dec_part = s.split(".")
    else:
        int_part = str(int(round(val)))
        dec_part = ""
    if len(int_part) > 3:
        last3 = int_part[-3:]
        rem = int_part[:-3]
        groups: list[str] = []
        while len(rem) > 2:
            groups.insert(0, rem[-2:])
            rem = rem[:-2]
        if rem:
            groups.insert(0, rem)
        formatted = ",".join(groups) + "," + last3
    else:
        formatted = int_part
    return f"{formatted}.{dec_part}" if dec_part else formatted


def _smart_round_distractor(raw_val: float, ref_val: float, decimals: int) -> float:
    if decimals > 0:
        return round(raw_val, decimals)
    if ref_val >= 100_000 and int(round(ref_val)) % 1000 == 0:
        return float(int(round(raw_val / 1000.0)) * 1000)
    if ref_val >= 10_000 and int(round(ref_val)) % 500 == 0:
        return float(int(round(raw_val / 500.0)) * 500)
    if ref_val >= 1_000 and int(round(ref_val)) % 100 == 0:
        return float(int(round(raw_val / 100.0)) * 100)
    if ref_val >= 100 and int(round(ref_val)) % 10 == 0:
        return float(int(round(raw_val / 10.0)) * 10)
    return float(max(1, int(round(raw_val))))


_SOLVED_SECTION_TAIL_RE = re.compile(
    r"(?m)^[ \t]*(?:"
    r"\d{1,2}\.\s+[A-Z][A-Z0-9\s,/&\-\(\)•:]{4,}$"
    r"|(?:Review\s+of\s+NRV|Disclosures|Quick\s+Revision|Important\s+notes|PREPARED\s+FOR\b).*$"
    r")"
)


def _build_four_options_from_solution(
    qnum: int,
    idx: int,
    title: str,
    stem: str,
    solution: str,
) -> tuple[list[dict[str, str]], str]:
    """Deterministically build 4 realistic ICAI options (A-D) and return (options, correctOptionId)
    from a solved practical/conceptual question's stem + Solution working."""
    target_slot = (qnum + idx) % 4
    correct_letter = VALID_LETTERS[target_slot]

    # Case 1a: Two named product closing stocks at end of solution (e.g. "Closing stock MP1 \n 800 × ₹32.43 \n ₹25,944")
    mp_hits = list(
        re.finditer(
            r"(?im)Closing\s+(?:stock\s+)?([A-Z]{1,4}\d)\b(?:[ \t]*\n[^\n]*?[×*÷/][^\n]*)?[ \t]*\n[ \t]*(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d+)?)\b"
            r"|Closing\s+(?:stock\s+)?([A-Z]{1,4}\d)\b[ \t:=\-–—•]*(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d+)?)\b",
            solution,
        )
    )
    if len(mp_hits) >= 2 and (len(solution.strip()) - mp_hits[-1].end()) <= 25:
        m_prev, m_last = mp_hits[-2], mp_hits[-1]
        p1 = m_prev.group(1) or m_prev.group(3)
        s1 = m_prev.group(2) or m_prev.group(4)
        p2 = m_last.group(1) or m_last.group(3)
        s2 = m_last.group(2) or m_last.group(4)
        raw1, raw2 = float(s1.replace(",", "")), float(s2.replace(",", ""))
        dec1 = len(s1.split(".")[1]) if "." in s1 else 0
        dec2 = len(s2.split(".")[1]) if "." in s2 else 0
        correct_txt = f"{p1}: ₹{_format_inr_amount(raw1, dec1)}; {p2}: ₹{_format_inr_amount(raw2, dec2)}"
        distractors = [
            f"{p1}: ₹{_format_inr_amount(_smart_round_distractor(raw1 * 1.10, raw1, dec1), dec1)}; {p2}: ₹{_format_inr_amount(_smart_round_distractor(raw2 * 1.10, raw2, dec2), dec2)}",
            f"{p1}: ₹{_format_inr_amount(_smart_round_distractor(raw1 * 0.90, raw1, dec1), dec1)}; {p2}: ₹{_format_inr_amount(_smart_round_distractor(raw2 * 1.15, raw2, dec2), dec2)}",
            f"{p1}: ₹{_format_inr_amount(raw1, dec1)}; {p2}: ₹{_format_inr_amount(_smart_round_distractor(raw2 * 1.22, raw2, dec2), dec2)}",
        ]
        ordered_txts = list(distractors)
        ordered_txts.insert(target_slot, correct_txt)
        return ([{"id": VALID_LETTERS[i], "text": ordered_txts[i]} for i in range(4)], correct_letter)

    # Case 1b: Two numbered situations (i) ... ₹X and (ii) ... ₹Y
    sit_i = re.search(
        r"(?is)\(i\)[^\(\n]*(?:\n[^\(\n]*){0,2}?(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d+)?)", solution
    )
    sit_ii = re.search(
        r"(?is)\(ii\)[^\(\n]*(?:\n[^\(\n]*){0,2}?(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d+)?)", solution
    )
    if sit_i and sit_ii and "(i)" in stem.lower() and "(ii)" in stem.lower():
        part_split = re.split(r"(?i)(?=\(ii\))", solution, maxsplit=1)
        r_i_all = re.findall(r"(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d+)?)", part_split[0], flags=re.I)
        r_ii_all = (
            re.findall(r"(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d+)?)", part_split[1], flags=re.I)
            if len(part_split) > 1
            else []
        )
        if r_i_all and r_ii_all:
            v1 = float(r_i_all[-1].replace(",", ""))
            v2 = float(r_ii_all[-1].replace(",", ""))
            correct_txt = f"(i) ₹{_format_inr_amount(v1)} and (ii) ₹{_format_inr_amount(v2)}"
            distractors = [
                f"(i) ₹{_format_inr_amount(v1)} and (ii) ₹{_format_inr_amount(_smart_round_distractor(v2 * 1.08, v2, 0))}",
                f"(i) ₹{_format_inr_amount(_smart_round_distractor(v1 * 1.12, v1, 0))} and (ii) ₹{_format_inr_amount(v2)}",
                f"(i) ₹{_format_inr_amount(_smart_round_distractor(v1 * 0.92, v1, 0))} and (ii) ₹{_format_inr_amount(_smart_round_distractor(v2 * 0.92, v2, 0))}",
            ]
            ordered_txts = list(distractors)
            ordered_txts.insert(target_slot, correct_txt)
            return ([{"id": VALID_LETTERS[i], "text": ordered_txts[i]} for i in range(4)], correct_letter)

    # Case 2: Authoritative final ₹ / Rs. figure in Solution (e.g. "₹2,80,000", "Rs. 1.80 lakh", "₹23,437.50")
    money_re = re.compile(
        r"(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d+)?)(?:\s*(lakh|lakhs|crore|crores))?",
        re.IGNORECASE,
    )
    sol_money = list(money_re.finditer(solution))
    if sol_money:
        final_m = sol_money[-1]
        num_str = final_m.group(1)
        unit_raw = (final_m.group(2) or "").strip().lower()
        unit_suffix = f" {unit_raw}" if unit_raw else ""
        decimals = len(num_str.split(".")[1]) if "." in num_str else 0
        val = float(num_str.replace(",", ""))
        if val > 0:
            correct_txt = f"₹{_format_inr_amount(val, decimals)}{unit_suffix}"
            seen_vals: list[float] = [val]
            distractor_txts: list[str] = []

            # Prefer intermediate numbers from the same solution/stem that share scale & unit
            pool_matches = list(money_re.finditer(solution)) + list(money_re.finditer(stem))
            for pm in reversed(pool_matches):
                p_unit = (pm.group(2) or "").strip().lower()
                if bool(p_unit) != bool(unit_raw):
                    continue
                pv = float(pm.group(1).replace(",", ""))
                if pv <= 0 or any(abs(pv - sv) <= max(0.005, abs(val) * 0.015) for sv in seen_vals):
                    continue
                if 0.35 * val <= pv <= 2.75 * val:
                    p_dec = len(pm.group(1).split(".")[1]) if "." in pm.group(1) else decimals
                    seen_vals.append(pv)
                    distractor_txts.append(f"₹{_format_inr_amount(pv, p_dec)}{unit_suffix}")
                    if len(distractor_txts) >= 3:
                        break

            # Also check bare table numbers on lines near the end of Solution (e.g. "Total / 88 / 84 / 76")
            if len(distractor_txts) < 3:
                for bare_m in reversed(list(re.finditer(r"(?m)^\s*([\d,]+(?:\.\d+)?)\s*$", solution))):
                    bv = float(bare_m.group(1).replace(",", ""))
                    if bv <= 0 or any(abs(bv - sv) <= max(0.005, abs(val) * 0.015) for sv in seen_vals):
                        continue
                    if 0.45 * val <= bv <= 2.25 * val:
                        b_dec = len(bare_m.group(1).split(".")[1]) if "." in bare_m.group(1) else decimals
                        seen_vals.append(bv)
                        distractor_txts.append(f"₹{_format_inr_amount(bv, b_dec)}{unit_suffix}")
                        if len(distractor_txts) >= 3:
                            break

            for mult in (1.10, 0.90, 1.20, 0.85, 1.25, 0.75):
                if len(distractor_txts) >= 3:
                    break
                cand = _smart_round_distractor(val * mult, val, decimals)
                if cand <= 0 or any(abs(cand - sv) <= max(0.005, abs(val) * 0.01) for sv in seen_vals):
                    cand = round(val * mult + (1 if mult > 1 else -1) * (0.1 if decimals else 5), decimals)
                if cand > 0 and all(abs(cand - sv) > 1e-6 for sv in seen_vals):
                    seen_vals.append(cand)
                    distractor_txts.append(f"₹{_format_inr_amount(cand, decimals)}{unit_suffix}")

            ordered_txts = distractor_txts[:3]
            ordered_txts.insert(target_slot, correct_txt)
            return ([{"id": VALID_LETTERS[i], "text": ordered_txts[i]} for i in range(4)], correct_letter)

    # Case 3: Conceptual / Accounting policy conclusion (no ₹ amount in solution)
    sol_clean_lines = [
        ln.strip()
        for ln in solution.splitlines()
        if ln.strip() and not re.match(r"(?i)^exam\s*point\b", ln.strip())
    ]
    sol_prose = re.sub(r"\s+", " ", " ".join(sol_clean_lines)).strip()
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", sol_prose) if len(s.strip()) >= 18]

    chosen = ""
    for sent in sentences:
        if re.search(
            r"\b(?:inventory\s+under\s+AS\s*2|lower\s+of\s+(?:historical\s+)?cost\s+and\s+NRV|not\s+correct|should\s+be\s+valued|recognised\s+as\s+an\s+expense)\b",
            sent,
            re.I,
        ):
            chosen = sent
            break
    if not chosen:
        chosen = sentences[0] if sentences else sol_prose[:140]
    if len(chosen) > 155:
        chosen = chosen[:152].rsplit(" ", 1)[0].rstrip(",;:") + "."

    low_ctx = (title + " " + stem + " " + sol_prose).lower()
    if "scrap" in low_ctx or "empty bottle" in low_ctx or "other income" in low_ctx:
        distractors = [
            "They are not assets; sale proceeds should be credited directly to Other Income only when realised.",
            "They are intangible items outside AS 2 and must be carried at nominal value of ₹1.",
            "They are treated as property, plant and equipment under AS 10 and depreciated over useful life.",
        ]
    elif "export" in low_ctx or "realisable value" in low_ctx or "policy" in low_ctx:
        distractors = [
            "The valuation policy is valid under AS 2 since firm export contracts exist at the Balance Sheet date.",
            "Finished goods should be valued at net realisable value excluding export cash incentives.",
            "Finished goods should always be valued strictly at historical cost without comparing NRV.",
        ]
    else:
        distractors = [
            "Recognise the entire amount directly in Reserves and Surplus without routing through Profit and Loss.",
            "Value strictly at estimated selling price without deducting completion or selling costs.",
            "Defer recognition completely until physical cash realisation in the subsequent accounting period.",
        ]

    ordered_txts = distractors[:3]
    ordered_txts.insert(target_slot, chosen)
    return ([{"id": VALID_LETTERS[i], "text": ordered_txts[i]} for i in range(4)], correct_letter)


def convert_solved_questions_from_text(
    raw_text: str,
    default_marks: int = 1,
) -> list[dict[str, Any]]:
    """Deterministically convert Topic-Wise Summary / Solved Practical Question blocks
    (`Question N — Title ... Solution ...`) into 4-option Live Quiz MCQs with answers & workings."""
    cleaned = _clean_text(raw_text)
    if not cleaned:
        return []

    q_block_re = re.compile(
        r"(?m)(?=^[ \t]*(?:Practical\s+)?(?:Question|Illustration|Problem|Example)\s+\d{1,3}\b(?:\s*[\—\–\-\:\.•]\s*|\s*\n))"
    )
    raw_blocks = q_block_re.split(cleaned)
    if len(raw_blocks) < 2:
        return []

    out: list[dict[str, Any]] = []
    for raw_blk in raw_blocks[1:]:
        blk = _SOLVED_SECTION_TAIL_RE.split(raw_blk.strip(), maxsplit=1)[0].strip()
        hdr_m = re.match(
            r"^(?:Practical\s+)?(?:Question|Illustration|Problem|Example)\s+(\d{1,3})\b(?:\s*[\—\–\-\:\.•]\s*([^\n]*))?\s*\n(.+)$",
            blk,
            re.DOTALL | re.IGNORECASE,
        )
        if not hdr_m:
            continue
        qnum = int(hdr_m.group(1))
        q_title = (hdr_m.group(2) or "").strip()
        rest = hdr_m.group(3).strip()

        sol_split = re.split(
            r"(?im)^[ \t]*(?:Solution|Suggested\s+Answer|Answer)\s*:?[ \t]*\n",
            rest,
            maxsplit=1,
        )
        if len(sol_split) < 2:
            continue
        stem_raw, sol_raw = sol_split[0].strip(), sol_split[1].strip()
        if len(stem_raw) < 15 or len(sol_raw) < 5:
            continue

        stem_single = re.sub(r"\s+", " ", stem_raw).strip()
        case_title = ""
        case_study = ""
        prompt_text = stem_single

        # For long multi-fact integrated problems (>= 310 chars), surface the scenario cleanly in caseStudy
        if len(stem_single) >= 310:
            sents = [s.strip() for s in re.split(r"(?<=[.?!])\s+", stem_single) if s.strip()]
            if len(sents) >= 3:
                case_title = f"Case Scenario — {q_title}"[:200] if q_title else f"Case Scenario (Q.{qnum})"
                case_study = " ".join(sents[:-1])[:12000]
                prompt_text = sents[-1]

        options, correct_ltr = _build_four_options_from_solution(
            qnum=qnum,
            idx=len(out) + 1,
            title=q_title,
            stem=stem_single,
            solution=sol_raw,
        )
        explanation_clean = re.sub(r"\n{2,}", "\n", sol_raw).strip()[:1200]
        marks = max(1, int(default_marks or 1))

        out.append(
            {
                "id": f"Q{len(out) + 1}",
                "number": qnum,
                "caseTitle": case_title,
                "caseStudy": case_study,
                "prompt": prompt_text,
                "options": options,
                "correctOptionId": correct_ltr,
                "explanation": explanation_clean,
                "marks": marks,
            }
        )

    return out


async def convert_solved_questions_with_ai(
    solved_questions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Optionally polish 4-option distractors for solved topic-wise questions via Groq when GROQ_API_KEY is set,
    preserving exact question count, numbers, prompts, caseStudies, and explanations."""
    api_key = (os.environ.get("GROQ_API_KEY") or "").strip()
    if not api_key or not solved_questions:
        return solved_questions
    try:
        import httpx
    except Exception:
        return solved_questions

    system_prompt = (
        "You convert CA Intermediate solved practical/conceptual questions into crisp 4-option ICAI MCQs (A, B, C, D). "
        "For each item given, keep the exact factual answer from its Solution as the correct option and craft 3 plausible "
        "ICAI accounting trap distractors. Return strict JSON ONLY: "
        "{\"items\": [{\"index\": 1, \"options\": [{\"id\":\"A\",\"text\":\"...\"},{\"id\":\"B\",\"text\":\"...\"},"
        "{\"id\":\"C\",\"text\":\"...\"},{\"id\":\"D\",\"text\":\"...\"}], \"correctOptionId\": \"B\"}]}"
    )

    updated = [dict(q) for q in solved_questions]
    async with httpx.AsyncClient(timeout=40.0) as client:
        for b_start in range(0, len(updated), 8):
            batch = updated[b_start : b_start + 8]
            lines = []
            for offset, q in enumerate(batch):
                g_idx = b_start + offset + 1
                ctx = (f"{q.get('caseStudy')} " if q.get("caseStudy") else "") + str(q.get("prompt") or "")
                lines.append(
                    f"Item {g_idx} (Q.{q.get('number')}): {ctx[:340]}\n"
                    f"Official Solution: {str(q.get('explanation') or '')[:360]}"
                )
            user_msg = "\n\n".join(lines)
            for model in GROQ_PARSE_MODELS:
                try:
                    resp = await client.post(
                        "https://api.groq.com/openai/v1/chat/completions",
                        headers={"Authorization": f"Bearer {api_key}"},
                        json={
                            "model": model,
                            "temperature": 0.1,
                            "max_tokens": 2000,
                            "response_format": {"type": "json_object"},
                            "messages": [
                                {"role": "system", "content": system_prompt},
                                {"role": "user", "content": user_msg},
                            ],
                        },
                    )
                    if resp.status_code != 200:
                        continue
                    msg = (resp.json().get("choices") or [{}])[0].get("message") or {}
                    parsed = _extract_json_dict((msg.get("content") or "").strip())
                    items = parsed.get("items") if isinstance(parsed, dict) else None
                    if isinstance(items, list) and items:
                        for it in items:
                            if not isinstance(it, dict):
                                continue
                            idx_val = it.get("index")
                            ans_ltr = _normalize_letter(it.get("correctOptionId"))
                            raw_opts = it.get("options")
                            if (
                                isinstance(idx_val, int)
                                and 1 <= idx_val <= len(updated)
                                and ans_ltr in VALID_LETTERS
                                and isinstance(raw_opts, list)
                                and len(raw_opts) == 4
                            ):
                                norm_opts = []
                                for o_i, ro in enumerate(raw_opts):
                                    if isinstance(ro, dict) and str(ro.get("text") or "").strip():
                                        norm_opts.append(
                                            {"id": VALID_LETTERS[o_i], "text": _clean_text(str(ro["text"]))}
                                        )
                                if len(norm_opts) == 4:
                                    updated[idx_val - 1]["options"] = norm_opts
                                    updated[idx_val - 1]["correctOptionId"] = ans_ltr
                        break
                except Exception as exc:
                    logger.warning("[live-quiz-pdf] Solved-Q AI polish %s skipped: %s", model, type(exc).__name__)
    return updated


async def extract_daily_mcqs(
    *,
    pdf_bytes: Optional[bytes] = None,
    raw_text: Optional[str] = None,
    answer_pdf_bytes: Optional[bytes] = None,
    answer_raw_text: Optional[str] = None,
    default_marks: int = 1,
) -> dict[str, Any]:
    """Main entry point: parse Questions PDF (and optional separate Answer Key PDF) into Live Quiz questions."""
    warnings: list[str] = []
    page_count = 0
    combined_text = ""

    if pdf_bytes:
        pages, pdf_warnings = extract_pdf_pages_text(pdf_bytes)
        warnings.extend(pdf_warnings)
        page_count = len(pages)
        combined_text = "\n\n".join(p for p in pages if p and p.strip())

    if raw_text and raw_text.strip():
        combined_text = (combined_text + "\n\n" + raw_text.strip()).strip()

    cleaned = _clean_text(combined_text)
    if len(cleaned) < 20:
        if pdf_bytes:
            vision_qs = await parse_scanned_pdf_with_vision(pdf_bytes, default_marks=default_marks)
            if vision_qs:
                if answer_pdf_bytes or (answer_raw_text and answer_raw_text.strip()):
                    merged_v = await apply_answer_key_pdf_to_questions(
                        existing_questions=vision_qs,
                        answer_pdf_bytes=answer_pdf_bytes,
                        answer_raw_text=answer_raw_text,
                    )
                    vision_qs = merged_v["questions"]
                    warnings.extend(merged_v.get("warnings") or [])
                missing_v = 0
                for idx, q in enumerate(vision_qs, start=1):
                    q["id"] = f"Q{idx}"
                    if q.get("correctOptionId") not in VALID_LETTERS:
                        q["correctOptionId"] = ""
                        missing_v += 1
                warnings.append("Extracted questions from scanned/image PDF using Vision OCR — please verify text & keys below.")
                return {
                    "ok": True,
                    "pageCount": page_count,
                    "extractionMethod": "vision_ocr",
                    "questionCount": len(vision_qs),
                    "missingAnswerKeyCount": missing_v,
                    "missingAnswerCount": missing_v,
                    "questions": vision_qs,
                    "warnings": warnings,
                }
        return {
            "ok": False,
            "pageCount": page_count,
            "extractionMethod": "none",
            "questionCount": 0,
            "missingAnswerKeyCount": 0,
            "missingAnswerCount": 0,
            "questions": [],
            "warnings": warnings + [
                "Could not extract readable text from this PDF (it may be a scanned image-only PDF). "
                "Please upload a text-selectable PDF or paste the questions text."
            ],
        }

    # Pass combined_text so 2-column option spacing is preserved during option boundary detection
    regex_questions = parse_mcqs_from_text(combined_text, default_marks=default_marks)
    ai_questions = await parse_mcqs_with_ai(cleaned, default_marks=default_marks)

    method = "deterministic"
    final_questions = regex_questions

    if ai_questions:
        # Prefer AI extraction when it found at least as many questions or regex missed unstructured stems,
        # while backfilling any answer keys/explanations that deterministic parsing caught — keyed by
        # (chapter_run_idx, question_number) so multi-chapter PDFs never cross-contaminate Q1..QN!
        _, regex_coords = _build_question_chapter_runs(regex_questions)
        _, ai_coords = _build_question_chapter_runs(ai_questions)
        regex_by_coord = {
            regex_coords[i]: rq for i, rq in enumerate(regex_questions)
        }
        for i_a, aq in enumerate(ai_questions):
            rq = regex_by_coord.get(ai_coords[i_a])
            if rq:
                if not aq.get("correctOptionId") and rq.get("correctOptionId"):
                    aq["correctOptionId"] = rq["correctOptionId"]
                if not aq.get("explanation") and rq.get("explanation"):
                    aq["explanation"] = rq["explanation"]
                if not aq.get("caseStudy") and rq.get("caseStudy"):
                    aq["caseStudy"] = aq["caseStudy"] or rq["caseStudy"]
                    aq["caseTitle"] = rq.get("caseTitle") or "Case Scenario"
        if len(ai_questions) >= len(regex_questions) or not regex_questions:
            final_questions = ai_questions
            method = "ai+deterministic" if regex_questions else "ai"
        else:
            # Regex found more questions (e.g. long PDF); enrich regex questions with AI keys/explanations
            ai_by_coord = {
                ai_coords[i]: aq for i, aq in enumerate(ai_questions)
            }
            for i_r, rq in enumerate(regex_questions):
                aq = ai_by_coord.get(regex_coords[i_r])
                if aq:
                    if not rq.get("correctOptionId") and aq.get("correctOptionId"):
                        rq["correctOptionId"] = aq["correctOptionId"]
                    if not rq.get("explanation") and aq.get("explanation"):
                        rq["explanation"] = aq["explanation"]
                    if not rq.get("caseStudy") and aq.get("caseStudy"):
                        rq["caseStudy"] = aq["caseStudy"]
                        rq["caseTitle"] = aq.get("caseTitle") or "Case Scenario"
            final_questions = regex_questions
            method = "deterministic+ai"

    # Fallback A: Topic-Wise Summary / Solved Practical Questions PDF (e.g. "Question 6 — ... Solution ...")
    if not final_questions:
        solved_mcqs = convert_solved_questions_from_text(combined_text, default_marks=default_marks)
        if solved_mcqs:
            had_ai_key = bool((os.environ.get("GROQ_API_KEY") or "").strip())
            if had_ai_key:
                solved_mcqs = await convert_solved_questions_with_ai(solved_mcqs)
            final_questions = solved_mcqs
            method = "solved_questions+ai" if had_ai_key else "solved_questions_mcq"
            warnings.append(
                f"Auto-converted {len(solved_mcqs)} solved topic-wise question(s) from this Summary/Notes PDF into 4-option Live Quiz MCQs with official answers & solutions — review options below before publishing."
            )

    # Fallback B: Detect if Mentor uploaded a Separate Answer Key / Suggested Solutions PDF into Step 1A
    if not final_questions:
        ans_only_map, ans_only_ordered = parse_answer_key_with_order(cleaned, _skip_reprinted_mcqs=True)
        ans_only_runs = _build_answer_chapter_runs(ans_only_ordered)
        total_detected_answers = max(
            len(ans_only_map),
            sum(len(r) for r in ans_only_runs),
        )
        if total_detected_answers >= 2:
            return {
                "ok": False,
                "detectedAsAnswerKeyPdf": True,
                "detectedAnswerCount": total_detected_answers,
                "pageCount": page_count,
                "answerPageCount": 0,
                "matchedAnswerCount": 0,
                "extractionMethod": "answer_key_detected",
                "questionCount": 0,
                "missingAnswerKeyCount": 0,
                "missingAnswerCount": 0,
                "questions": [],
                "warnings": warnings + [
                    f"This file contains {total_detected_answers} Answer Key / Suggested Solution entries (no question stems). "
                    "Placed in Step 1B — now upload your Questions PDF in Step 1A to pair them automatically!"
                ],
            }

    answer_page_count = 0
    matched_answer_count = 0
    if final_questions and (answer_pdf_bytes or (answer_raw_text and answer_raw_text.strip())):
        ans_res = await apply_answer_key_pdf_to_questions(
            existing_questions=final_questions,
            answer_pdf_bytes=answer_pdf_bytes,
            answer_raw_text=answer_raw_text,
        )
        final_questions = ans_res["questions"]
        answer_page_count = ans_res.get("answerPageCount") or 0
        matched_answer_count = ans_res.get("matchedAnswerCount") or 0
        warnings.extend(ans_res.get("warnings") or [])

    # Re-index clean IDs Q1..QN
    missing_keys = 0
    for idx, q in enumerate(final_questions, start=1):
        q["id"] = f"Q{idx}"
        if q.get("correctOptionId") not in VALID_LETTERS:
            q["correctOptionId"] = ""
            missing_keys += 1

    if not final_questions:
        warnings.append(
            "No standard A/B/C/D multiple-choice questions were detected. You can add or paste questions manually below."
        )
    elif missing_keys > 0 and not (answer_pdf_bytes or (answer_raw_text and answer_raw_text.strip())):
        if missing_keys == len(final_questions):
            warnings.append(
                "Questions extracted! Now upload your separate Answer Key / Solutions PDF (Step 1B) to auto-fill all answers & explanations, or select A/B/C/D below."
            )
        else:
            warnings.append(
                f"{missing_keys} question(s) still need an Answer Key — upload a separate Answer Key PDF or click A/B/C/D on those highlighted questions."
            )

    return {
        "ok": len(final_questions) > 0,
        "pageCount": page_count,
        "answerPageCount": answer_page_count,
        "matchedAnswerCount": matched_answer_count,
        "extractionMethod": method,
        "questionCount": len(final_questions),
        "missingAnswerKeyCount": missing_keys,
        "missingAnswerCount": missing_keys,
        "questions": final_questions,
        "warnings": warnings,
    }
