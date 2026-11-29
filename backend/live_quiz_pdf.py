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


def extract_pdf_pages_text(pdf_bytes: bytes) -> tuple[list[str], list[str]]:
    """Extract per-page UTF-8 text from PDF bytes using PyMuPDF + pypdf (+ pikepdf repair fallback)."""
    warnings: list[str] = []
    if not pdf_bytes or b"%PDF" not in pdf_bytes[:1024]:
        raise ValueError("Uploaded file is not a valid PDF document.")
    if not pdf_bytes.startswith(b"%PDF"):
        idx = pdf_bytes.find(b"%PDF")
        pdf_bytes = pdf_bytes[idx:]

    def _read_with_pymupdf(raw: bytes) -> list[str]:
        import pymupdf

        out: list[str] = []
        with pymupdf.open(stream=raw, filetype="pdf") as doc:
            for page in doc:
                try:
                    out.append(page.get_text("text") or "")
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
                out.append(page.extract_text() or "")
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

    return pages, warnings


def _clean_text(raw: str) -> str:
    text = (raw or "").replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u00a0", " ").replace("\uf0b7", "•")
    # Collapse excessive blank lines while preserving paragraph structure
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


def _extract_answer_key_section(full_text: str) -> tuple[str, dict[int, dict[str, str]]]:
    """Split main question body from trailing Answer Key / Solutions section if present,
    and build {question_number: {'answer': 'B', 'explanation': '...'}}."""
    key_map: dict[int, dict[str, str]] = {}
    body_text = full_text

    # Detect explicit trailing Answer Key / Answers / Solutions heading
    heading_re = re.compile(
        r"(?im)^\s*(?:answer\s*key(?:\s*(?:&|and)\s*(?:solutions?|explanations?))?|answers?\s*(?:&|and)\s*(?:solutions?|explanations?)|answer\s*sheet|solutions?\s*(?:&|and)?\s*explanations?)\s*:?\s*$"
    )
    matches = list(heading_re.finditer(full_text))
    answer_section = ""
    if matches:
        # Take the last major Answer Key heading that sits after at least one short question
        split_match = matches[-1]
        if split_match.start() > 25:
            body_text = full_text[: split_match.start()].strip()
            answer_section = full_text[split_match.end() :].strip()

    scan_target = answer_section if answer_section else full_text

    # Pattern 1: compact table entries like "1. (B)", "2) C", "Q3: (a)", "4 - D"
    if answer_section:
        compact_re = re.compile(
            r"(?i)(?:^|[\s,;|\n])(?:Q\.?\s*)?(\d{1,3})\s*(?:[\.\)\:\-\–\—]|ans(?:wer)?\s*[:\-]?)\s*\(?([ABCD])\)(?=$|[\s,;|.\n\-–—:])"
        )
        for m in compact_re.finditer(answer_section):
            qnum = int(m.group(1))
            ans = _normalize_letter(m.group(2))
            if 1 <= qnum <= 200 and ans:
                key_map.setdefault(qnum, {})["answer"] = ans

        # Also match without parens: "1. B", "2. C", "Q.3 A"
        line_blocks = re.split(
            r"(?m)(?=^\s*(?:Q(?:uestion)?\.?\s*)?\d{1,3}\s*[\.\)\:\-])",
            answer_section,
        )
        for blk in line_blocks:
            blk = blk.strip()
            if not blk:
                continue
            m = re.match(
                r"(?is)^(?:Q(?:uestion)?\.?\s*)?(\d{1,3})\s*[\.\)\:\-]\s*(?:Ans(?:wer)?\s*[:\-]?\s*)?\(?([ABCD])\)?(?:\b|[\s\.\-\–\—\:])(.*)$",
                blk,
            )
            if m:
                qnum = int(m.group(1))
                ans = _normalize_letter(m.group(2))
                rest = (m.group(3) or "").strip()
                # Clean leading option text echo or "Reason:" / "Explanation:"
                rest = re.sub(
                    r"(?is)^(?:[^\n]{0,80}?\b(?:explanation|reason|solution|hint)\s*[:\-]\s*)",
                    "",
                    rest,
                ).strip()
                rest = re.sub(r"^[\-\–\—\:\.\)]+\s*", "", rest).strip()
                if 1 <= qnum <= 200 and ans:
                    entry = key_map.setdefault(qnum, {})
                    entry["answer"] = ans
                    if rest and len(rest) >= 4:
                        entry["explanation"] = rest[:1200]

    # Also catch inline compact grid anywhere at bottom e.g. "1-A 2-B 3-C 4-D"
    grid_re = re.compile(r"\b(\d{1,3})\s*[\-\:\=]\s*\(?([ABCD])\)\b", re.IGNORECASE)
    grid_hits = list(grid_re.finditer(scan_target))
    if len(grid_hits) >= 3:
        for m in grid_hits:
            qnum = int(m.group(1))
            ans = _normalize_letter(m.group(2))
            if 1 <= qnum <= 200 and ans:
                key_map.setdefault(qnum, {}).setdefault("answer", ans)

    return body_text, key_map


def parse_mcqs_from_text(
    raw_text: str,
    default_marks: int = 1,
) -> list[dict[str, Any]]:
    """Deterministic regex parser for standard numbered MCQs + Answer Keys."""
    cleaned = _clean_text(raw_text)
    if not cleaned:
        return []

    body_text, key_map = _extract_answer_key_section(cleaned)

    # Split into numbered question blocks: "1.", "Q1.", "Q.1", "Question 1:"
    q_split_re = re.compile(
        r"(?m)(?=^\s*(?:Q(?:uestion)?\s*\.?\s*\d{1,3}\s*[\.\)\:\-]?|\d{1,3}\s*[\.\)])\s+\S)"
    )
    raw_blocks = q_split_re.split(body_text)
    questions: list[dict[str, Any]] = []

    for block in raw_blocks:
        block = block.strip()
        if not block:
            continue
        header_m = re.match(
            r"^\s*(?:Q(?:uestion)?\s*\.?\s*(\d{1,3})\s*[\.\)\:\-]?|(\d{1,3})\s*[\.\)])\s+(.*)$",
            block,
            re.DOTALL | re.IGNORECASE,
        )
        if not header_m:
            continue
        qnum = int(header_m.group(1) or header_m.group(2))
        content = header_m.group(3).strip()

        # Extract inline Answer / Explanation at the bottom of the question block if present
        inline_ans: Optional[str] = None
        inline_exp = ""

        exp_m = re.search(
            r"(?im)^\s*(?:explanation|reason|solution|working\s*note|hint)\s*[:\-]\s*(.+)$",
            content,
            re.DOTALL,
        )
        if exp_m:
            inline_exp = exp_m.group(1).strip()[:1200]
            content = content[: exp_m.start()].strip()

        ans_m = re.search(
            r"(?im)(?:^|\n)\s*(?:correct\s*(?:answer|option)|ans(?:wer)?|key)\s*[:\-\=]?\s*\(?([ABCD])\)?(?:\b|[\s\.\)])(.*)$",
            content,
            re.DOTALL,
        )
        if ans_m:
            inline_ans = _normalize_letter(ans_m.group(1))
            trailing = (ans_m.group(2) or "").strip()
            if trailing and not inline_exp:
                trailing = re.sub(
                    r"(?i)^[\-\–\—\:\.\)]*\s*(?:explanation|reason|solution)?\s*[:\-]?\s*",
                    "",
                    trailing,
                ).strip()
                if len(trailing) >= 6:
                    inline_exp = trailing[:1200]
            content = content[: ans_m.start()].strip()

        # Detect explicit marks in prompt, e.g. "(2 Marks)" or "[2 marks]"
        marks = max(1, int(default_marks or 1))
        marks_m = re.search(r"[\(\[]\s*(\d{1,2})\s*marks?\s*[\)\]]", content, re.IGNORECASE)
        if marks_m:
            detected_marks = int(marks_m.group(1))
            if 1 <= detected_marks <= 10:
                marks = detected_marks

        # Parse options A, B, C, D (supports both line-start and multi-column inline options)
        opt_pattern = re.compile(
            r"(?:^|\n|\s{2,})(?:\(([A-Da-d])\)|([A-Da-d])[\.\)])\s+",
        )
        opt_matches = list(opt_pattern.finditer(content))
        selected_matches = []
        # Find a clean sequence starting with A
        for idx, om in enumerate(opt_matches):
            letter = (om.group(1) or om.group(2) or "").upper()
            if letter == "A":
                seq = [om]
                expected_next = ["B", "C", "D"]
                for nxt in opt_matches[idx + 1 :]:
                    nl = (nxt.group(1) or nxt.group(2) or "").upper()
                    if expected_next and nl == expected_next[0]:
                        seq.append(nxt)
                        expected_next.pop(0)
                if len(seq) >= 2:
                    selected_matches = seq
                    break

        if len(selected_matches) < 2:
            continue

        prompt_text = content[: selected_matches[0].start()].strip()
        if not prompt_text:
            continue

        options: list[dict[str, str]] = []
        for idx, om in enumerate(selected_matches):
            letter = (om.group(1) or om.group(2) or "").upper()
            start_pos = om.end()
            end_pos = (
                selected_matches[idx + 1].start()
                if idx + 1 < len(selected_matches)
                else len(content)
            )
            opt_text = content[start_pos:end_pos].strip()
            # Check if an asterisk or "[Correct]" marks the option directly
            if opt_text.endswith("*") and not inline_ans:
                inline_ans = letter
                opt_text = opt_text[:-1].strip()
            options.append({"id": letter, "text": opt_text})

        key_entry = key_map.get(qnum) or {}
        final_ans = inline_ans or key_entry.get("answer") or ""
        final_exp = inline_exp or key_entry.get("explanation") or ""

        questions.append(
            {
                "id": f"Q{len(questions) + 1}",
                "number": qnum,
                "prompt": prompt_text,
                "options": options,
                "correctOptionId": final_ans if final_ans in VALID_LETTERS else "",
                "explanation": final_exp,
                "marks": marks,
            }
        )

    return questions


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

    # Chunk large question bodies safely while always attaching the Answer Key tail
    max_chunk_chars = 18_000
    chunks: list[str] = []
    if len(body_text) <= max_chunk_chars:
        chunks.append(full_text[:24_000])
    else:
        paragraphs = body_text.split("\n\n")
        cur = ""
        for para in paragraphs:
            if len(cur) + len(para) + 2 > max_chunk_chars and cur:
                chunks.append(cur + ("\n\nANSWER KEY / SOLUTIONS:\n" + answer_tail[:6000] if answer_tail else ""))
                cur = para
            else:
                cur = f"{cur}\n\n{para}" if cur else para
        if cur:
            chunks.append(cur + ("\n\nANSWER KEY / SOLUTIONS:\n" + answer_tail[:6000] if answer_tail else ""))

    system_prompt = (
        "You extract CA Intermediate Daily MCQ questions and their official answers from PDF text. "
        "Return strict JSON with top-level key \"questions\" (an array). Each item MUST have:\n"
        "- \"number\": integer question number\n"
        "- \"prompt\": exact question text (include any short case stem that belongs to the question)\n"
        "- \"options\": array of 4 objects [{\"id\":\"A\",\"text\":\"...\"},{\"id\":\"B\",\"text\":\"...\"},{\"id\":\"C\",\"text\":\"...\"},{\"id\":\"D\",\"text\":\"...\"}]\n"
        "- \"correctOptionId\": \"A\", \"B\", \"C\", or \"D\" from the PDF's answer key/solution (or \"\" only if genuinely absent)\n"
        "- \"explanation\": brief explanation/reason from the PDF if present, else \"\"\n"
        "- \"marks\": integer marks (default " + str(max(1, int(default_marks or 1))) + ")\n"
        "Never invent questions that are not in the text, and preserve exact accounting/tax numbers and section references."
    )

    collected: list[Any] = []
    async with httpx.AsyncClient(timeout=45.0) as client:
        for chunk in chunks[:4]:
            parsed_chunk = None
            for model in GROQ_PARSE_MODELS:
                for use_json_mode in (True, False):
                    try:
                        payload: dict[str, Any] = {
                            "model": model,
                            "temperature": 0,
                            "max_completion_tokens": 6000,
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
                        content = resp.json()["choices"][0]["message"]["content"]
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


def _clean_explanation_tail(raw_tail: str, matched_opt_text: str = "") -> str:
    """Strip echoed option text and 'Reason:'/'Explanation:' prefixes from an answer block."""
    rest = (raw_tail or "").strip()
    if matched_opt_text:
        esc = re.escape(matched_opt_text.strip())
        if esc:
            rest = re.sub(
                rf"(?is)^[\-\–\—\:\.\)\s]*{esc}(?=$|\s*[\-\–\—\:\.\n\|])[\-\–\—\:\.\)\s]*",
                "",
                rest,
            ).strip()
    rest = re.sub(
        r"(?is)^(?:[^\n]{0,70}?\b(?:explanation|reason|solution|working\s*note|hint)\s*[:\-]\s*)",
        "",
        rest,
    ).strip()
    rest = re.sub(r"^[\-\–\—\:\.\)\|]+\s*", "", rest).strip()
    return rest[:1500] if len(rest) >= 3 else ""


def parse_answer_key_from_text(
    raw_text: str,
    existing_questions: Optional[list[dict[str, Any]]] = None,
) -> dict[int, dict[str, str]]:
    """Extract {question_number: {'answer': 'A'|'B'|'C'|'D', 'explanation': '...'}} from a
    dedicated Answer Key / Solutions PDF (or pasted answer text)."""
    cleaned = _clean_text(raw_text)
    if not cleaned:
        return {}

    key_map: dict[int, dict[str, str]] = {}
    questions_by_num: dict[int, dict[str, Any]] = {}
    if existing_questions:
        for idx, q in enumerate(existing_questions, start=1):
            qnum = int(q.get("number") or idx) if str(q.get("number") or "").isdigit() else idx
            questions_by_num[qnum] = q
            questions_by_num.setdefault(idx, q)

    # Case 1: The Answer PDF reprints full MCQs along with inline/trailing answers & solutions
    reprinted_mcqs = parse_mcqs_from_text(cleaned)
    for idx, rq in enumerate(reprinted_mcqs, start=1):
        qnum = int(rq.get("number") or idx)
        ans = _normalize_letter(rq.get("correctOptionId"))
        exp = (rq.get("explanation") or "").strip()
        if ans or exp:
            entry = key_map.setdefault(qnum, {})
            if ans:
                entry["answer"] = ans
            if exp:
                entry["explanation"] = exp[:1500]

    # Also run trailing answer-section extractor in case there is an Answer Key heading inside the doc
    _, sec_map = _extract_answer_key_section("QUESTION PLACEHOLDER FOR OFFSET PADDING\n" + cleaned)
    for qnum, val in sec_map.items():
        entry = key_map.setdefault(qnum, {})
        if val.get("answer") and not entry.get("answer"):
            entry["answer"] = val["answer"]
        if val.get("explanation") and not entry.get("explanation"):
            entry["explanation"] = val["explanation"]

    # Case 2: Standalone numbered Answer / Solution blocks
    # Split on lines starting with Q1 / Question 1 / Ans 1 / Answer 1 / Solution 1 / 1. / 1) / 1: / 1 - / 1 |
    block_split_re = re.compile(
        r"(?m)(?=^\s*(?:(?:Q(?:uestion)?|Ans(?:wer)?|Sol(?:ution)?)\s*\.?\s*\d{1,3}\b|\d{1,3}\s*(?:[\.\)\:\-\–\—\|]|\s+(?:Option\s*)?\(?[ABCDabcd]\)(?=$|[\s\.\,\;\:\-\–\—\|]))))"
    )
    blocks = block_split_re.split(cleaned)

    has_four_options_re = re.compile(
        r"(?is)(?:^|\n|\s{2,})(?:\(A\)|A[\.\)])\s+.+?(?:\(B\)|B[\.\)])\s+.+?(?:\(C\)|C[\.\)])\s+",
    )

    for raw_blk in blocks:
        blk = raw_blk.strip()
        if not blk:
            continue
        hdr_m = re.match(
            r"(?is)^(?:(?:Q(?:uestion)?|Ans(?:wer)?|Sol(?:ution)?)\s*\.?\s*(\d{1,3})\s*[\.\)\:\-\–\—\|]?|(\d{1,3})\s*(?:[\.\)\:\-\–\—\|]|\s+))(.*)$",
            blk,
        )
        if not hdr_m:
            continue
        qnum = int(hdr_m.group(1) or hdr_m.group(2))
        if not (1 <= qnum <= 300):
            continue
        body = (hdr_m.group(3) or "").strip()
        is_full_q_block = bool(has_four_options_re.search(body))

        found_ans: Optional[str] = None
        found_exp = ""

        # 2a. Explicit "Answer: (B)" / "Correct Option: C" / "Ans - (a)" anywhere in block
        explicit_m = re.search(
            r"(?is)\b(?:correct\s*(?:answer|option|choice)|ans(?:wer)?|key)\s*(?:is)?\s*[:\-\=\–\—]?\s*(?:option\s*)?\(?([ABCD])\)?(?=$|[\s\.\,\;\:\-\–\—\|\)])(.*)$",
            body,
        )
        if explicit_m:
            found_ans = _normalize_letter(explicit_m.group(1))
            trailing = explicit_m.group(2) or ""
            q_ref = questions_by_num.get(qnum)
            opt_txt = ""
            if q_ref and found_ans:
                for o in q_ref.get("options") or []:
                    if o.get("id") == found_ans:
                        opt_txt = o.get("text") or ""
                        break
            found_exp = _clean_explanation_tail(trailing, opt_txt)

        # 2b. Immediate answer letter right after the question number (only when NOT a 4-option question stem)
        if not found_ans and not is_full_q_block:
            direct_m = re.match(
                r"(?is)^(?:is\s+|[:\-\=\–\—\|]+\s*)?(?:option\s*)?(?:\(([ABCD])\)|([ABCD])(?=$|[\s\.\,\;\:\-\–\—\|\)]))(?:[\)\.\:\-\–\—\|]*)(.*)$",
                body,
            )
            if direct_m:
                found_ans = _normalize_letter(direct_m.group(1) or direct_m.group(2))
                trailing = direct_m.group(3) or ""
                # Guard against blocks that are actually multi-compact pairs like "1. (B)  2. (C)  3. (A)"
                if re.search(r"\b\d{1,3}\s*[\.\)\:\-]\s*\(?[ABCD]\)", trailing, re.I):
                    trailing = ""
                q_ref = questions_by_num.get(qnum)
                opt_txt = ""
                if q_ref and found_ans:
                    for o in q_ref.get("options") or []:
                        if o.get("id") == found_ans:
                            opt_txt = o.get("text") or ""
                            break
                found_exp = _clean_explanation_tail(trailing, opt_txt)

        # 2c. Option-text fallback when Answer PDF states the answer phrase without A/B/C/D letter
        if not found_ans and not is_full_q_block and qnum in questions_by_num:
            q_ref = questions_by_num[qnum]
            norm_body = re.sub(r"\s+", " ", body).strip().lower()
            matched_letters: list[tuple[str, str]] = []
            for o in q_ref.get("options") or []:
                otxt = str(o.get("text") or "").strip()
                norm_opt = re.sub(r"\s+", " ", otxt).strip().lower()
                if len(norm_opt) >= 3 and (
                    norm_body.startswith(norm_opt)
                    or re.match(rf"^(?:ans(?:wer)?\s*[:\-]?\s*)?{re.escape(norm_opt)}(?=$|[\s\.\,\;\-\–\—\:])", norm_body)
                ):
                    matched_letters.append((str(o.get("id") or ""), otxt))
            if len(matched_letters) == 1 and matched_letters[0][0] in VALID_LETTERS:
                found_ans, m_txt = matched_letters[0]
                found_exp = _clean_explanation_tail(body, m_txt)

        # Also extract standalone Reason/Explanation line if present and found_exp still empty
        if not found_exp:
            exp_line_m = re.search(
                r"(?im)^\s*(?:explanation|reason|solution|working\s*note|hint)\s*[:\-]\s*(.+)$",
                body,
                re.DOTALL,
            )
            if exp_line_m:
                found_exp = exp_line_m.group(1).strip()[:1500]

        if found_ans:
            entry = key_map.setdefault(qnum, {})
            entry.setdefault("answer", found_ans)
            if found_exp and not entry.get("explanation"):
                entry["explanation"] = found_exp

    # Case 3: Compact multi-column / inline / table pairs anywhere in the Answer PDF
    # (only scan lines that don't look like "(A) ... (B) ... (C) ..." option lists)
    non_option_lines = [
        ln for ln in cleaned.splitlines() if not re.match(r"^\s*(?:\([ABCDabcd]\)|[ABCDabcd][\.\)])\s+\S", ln)
    ]
    compact_target = "\n".join(non_option_lines)
    compact_pair_re = re.compile(
        r"(?i)(?:^|[\s,;|])(?:Q(?:uestion)?\.?\s*|Ans(?:wer)?\.?\s*)?(\d{1,3})\s*(?:[\.\)\:\-\–\—\=\|]+|\s+)\s*(?:Option\s*)?\(?([ABCD])\)(?=$|[\s,;|.\-\–\—\:])"
    )
    for m in compact_pair_re.finditer(compact_target):
        qnum = int(m.group(1))
        ans = _normalize_letter(m.group(2))
        if 1 <= qnum <= 300 and ans:
            key_map.setdefault(qnum, {}).setdefault("answer", ans)

    # Also match unparenthesized table/grid pairs like "1 - B", "1 | C", "1: A", "1. D"
    table_pair_re = re.compile(
        r"(?im)(?:^|[\s,;|])(?:Q\.?\s*)?(\d{1,3})\s*[\-\:\=\|]\s*([ABCD])(?=$|[\s,;|])"
    )
    for m in table_pair_re.finditer(compact_target):
        qnum = int(m.group(1))
        ans = _normalize_letter(m.group(2))
        if 1 <= qnum <= 300 and ans:
            key_map.setdefault(qnum, {}).setdefault("answer", ans)

    return key_map


async def match_answer_key_with_ai(
    answer_text: str,
    existing_questions: list[dict[str, Any]],
) -> dict[int, dict[str, str]]:
    """Use Groq models to match an Answer Key / Solutions PDF text against extracted MCQs."""
    api_key = (os.environ.get("GROQ_API_KEY") or "").strip()
    if not api_key or not answer_text.strip() or not existing_questions:
        return {}
    try:
        import httpx
    except Exception:
        return {}

    q_summary_lines: list[str] = []
    for idx, q in enumerate(existing_questions, start=1):
        qnum = int(q.get("number") or idx) if str(q.get("number") or "").isdigit() else idx
        opts_str = " | ".join(
            f"({o.get('id')}): {str(o.get('text') or '')[:120]}" for o in (q.get("options") or [])
        )
        q_summary_lines.append(f"Q{qnum} (index {idx}): {str(q.get('prompt') or '')[:220]} -> {opts_str}")

    system_prompt = (
        "You are an expert CA / ICAI exam evaluator. You are given a list of numbered MCQ questions "
        "and the text extracted from a separate Answer Key / Solutions PDF. "
        "Match each question to its correct option letter (A, B, C, or D) and concise explanation/solution "
        "from the Answer PDF (even if the Answer PDF states the answer text instead of the option letter). "
        "Return strict JSON ONLY with top-level key \"answers\": an array of objects with keys "
        "\"index\" (1-based question index), \"number\" (question number), "
        "\"correctOptionId\" (\"A\"|\"B\"|\"C\"|\"D\"|\"\"), and \"explanation\" (string)."
    )
    user_prompt = (
        "QUESTIONS:\n"
        + "\n".join(q_summary_lines[:100])
        + "\n\nSEPARATE ANSWER KEY / SOLUTIONS PDF TEXT:\n"
        + answer_text[:24_000]
    )

    out_map: dict[int, dict[str, str]] = {}
    async with httpx.AsyncClient(timeout=45.0) as client:
        for model in GROQ_PARSE_MODELS:
            for use_json_mode in (True, False):
                try:
                    payload: dict[str, Any] = {
                        "model": model,
                        "temperature": 0,
                        "max_completion_tokens": 5000,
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
                    data = _extract_json_dict(resp.json()["choices"][0]["message"]["content"])
                    items = data.get("answers") if isinstance(data, dict) else None
                    if isinstance(items, list) and items:
                        for item in items:
                            if not isinstance(item, dict):
                                continue
                            ans = _normalize_letter(
                                item.get("correctOptionId") or item.get("answer")
                            )
                            exp = _clean_text(str(item.get("explanation") or item.get("solution") or ""))[:1500]
                            for key_field in ("number", "index"):
                                raw_n = item.get(key_field)
                                if raw_n is not None and str(raw_n).isdigit():
                                    n = int(raw_n)
                                    if ans or exp:
                                        entry = out_map.setdefault(n, {})
                                        if ans:
                                            entry["answer"] = ans
                                        if exp:
                                            entry["explanation"] = exp
                        if out_map:
                            return out_map
                except Exception as exc:
                    logger.warning("[live-quiz-pdf] AI answer match %s skipped: %s", model, type(exc).__name__)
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
        for idx, q in enumerate(existing_questions[:60], start=1)
    )
    prompt = (
        "Read the Answer Key / Solutions shown in these PDF page images and match each question to A, B, C, or D "
        "plus any explanation/reason. Return strict JSON ONLY: "
        "{\"answers\": [{\"number\": 1, \"correctOptionId\": \"B\", \"explanation\": \"...\"}]}.\n\n"
        f"QUESTIONS:\n{q_brief}"
    )

    out_map: dict[int, dict[str, str]] = {}
    async with httpx.AsyncClient(timeout=55.0) as client:
        for i in range(0, len(page_urls), 3):
            content_blocks: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
            for u in page_urls[i : i + 3]:
                content_blocks.append({"type": "image_url", "image_url": {"url": u}})
            try:
                resp = await client.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}"},
                    json={
                        "model": GROQ_VISION_MODEL,
                        "temperature": 0,
                        "max_completion_tokens": 4500,
                        "messages": [{"role": "user", "content": content_blocks}],
                    },
                )
                if resp.status_code != 200:
                    continue
                parsed = _extract_json_dict(resp.json()["choices"][0]["message"]["content"])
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
                            if exp:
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

    if len(cleaned_ans) >= 3:
        key_map = parse_answer_key_from_text(cleaned_ans, existing_questions=existing_questions)
        # Run AI answer matcher if GROQ_API_KEY is available and deterministic missed any question or explanation
        need_ai = any(
            (int(q.get("number") or idx) not in key_map or not key_map[int(q.get("number") or idx)].get("answer"))
            for idx, q in enumerate(existing_questions, start=1)
        )
        if need_ai and existing_questions:
            ai_map = await match_answer_key_with_ai(cleaned_ans, existing_questions)
            if ai_map:
                method = "deterministic+ai" if key_map else "ai"
                for qnum, val in ai_map.items():
                    entry = key_map.setdefault(qnum, {})
                    if val.get("answer") and not entry.get("answer"):
                        entry["answer"] = val["answer"]
                    if val.get("explanation") and not entry.get("explanation"):
                        entry["explanation"] = val["explanation"]
    elif answer_pdf_bytes:
        vision_map = await parse_scanned_answer_pdf_with_vision(answer_pdf_bytes, existing_questions)
        if vision_map:
            key_map = vision_map
            method = "vision_ocr"
            warnings.append("Extracted Answer Key from scanned/image PDF via Vision OCR — please verify keys below.")

    if not key_map and len(cleaned_ans) < 3:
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
        raw_num = q.get("number")
        qnum = int(raw_num) if raw_num is not None and str(raw_num).isdigit() else idx
        hit = key_map.get(qnum) or key_map.get(idx) or {}
        ans = _normalize_letter(hit.get("answer"))
        exp = (hit.get("explanation") or "").strip()

        if ans in VALID_LETTERS:
            q["correctOptionId"] = ans
            matched_count += 1
        elif q.get("correctOptionId") not in VALID_LETTERS:
            q["correctOptionId"] = ""

        if exp:
            q["explanation"] = exp[:1500]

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

    regex_questions = parse_mcqs_from_text(cleaned, default_marks=default_marks)
    ai_questions = await parse_mcqs_with_ai(cleaned, default_marks=default_marks)

    method = "deterministic"
    final_questions = regex_questions

    if ai_questions:
        # Prefer AI extraction when it found at least as many questions or regex missed unstructured stems,
        # while backfilling any answer keys/explanations that deterministic parsing caught.
        regex_by_num = {q["number"]: q for q in regex_questions}
        for aq in ai_questions:
            rq = regex_by_num.get(aq["number"])
            if rq:
                if not aq.get("correctOptionId") and rq.get("correctOptionId"):
                    aq["correctOptionId"] = rq["correctOptionId"]
                if not aq.get("explanation") and rq.get("explanation"):
                    aq["explanation"] = rq["explanation"]
        if len(ai_questions) >= len(regex_questions) or not regex_questions:
            final_questions = ai_questions
            method = "ai+deterministic" if regex_questions else "ai"
        else:
            # Regex found more questions (e.g. long PDF); enrich regex questions with AI keys/explanations
            ai_by_num = {q["number"]: q for q in ai_questions}
            for rq in regex_questions:
                aq = ai_by_num.get(rq["number"])
                if aq:
                    if not rq.get("correctOptionId") and aq.get("correctOptionId"):
                        rq["correctOptionId"] = aq["correctOptionId"]
                    if not rq.get("explanation") and aq.get("explanation"):
                        rq["explanation"] = aq["explanation"]
            final_questions = regex_questions
            method = "deterministic+ai"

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
