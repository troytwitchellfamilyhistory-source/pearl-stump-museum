import hashlib
import json
import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path

import numpy as np
import streamlit as st
from PIL import Image, ImageOps

ARCHIVIST_MODEL = "gemini-3.8-flash"

_QA_STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "if", "then", "else", "when",
    "where", "why", "how", "what", "which", "who", "whom", "whose",
    "is", "are", "was", "were", "be", "been", "being", "have", "has", "had",
    "do", "does", "did", "will", "would", "could", "should", "may", "might",
    "can", "about", "for", "from", "in", "into", "of", "on", "to", "with",
    "at", "by", "as", "it", "its", "this", "that", "these", "those",
    "she", "he", "they", "her", "his", "their", "them", "we", "our", "you",
    "your", "my", "me", "i", "there", "here", "any", "some", "all", "many",
    "much", "more", "most", "other", "such", "no", "not", "only", "own",
    "same", "so", "than", "too", "very", "just", "tell", "show", "find",
    "say", "said", "talk", "talked", "mention", "mentioned", "museum",
    "archive", "records", "photos", "photo", "tapes", "tape", "letters",
    "letter", "family", "stump", "grandma", "pearl", "lucille",
}

_STRICT_SYSTEM_PROMPT = """You are the Archivist for the Lucille Pearl Stump Family Museum.
Answer the user's plain-English question using ONLY the verified museum records provided below (cassette tape summaries, timestamped Whisper transcripts, photo back notes, and scanned letters/documents).

Strict Rules:
1. Do NOT invent names, dates, relationships, or stories that are not explicitly in the provided museum excerpts.
2. Cite your sources inline in brackets using the exact item IDs and timestamps given (for example: [Tape 042 @ 14:22], [Robey562a.tif], or [StumpCardsLetters008e.tif]).
3. Check ALL provided excerpts—including photo back notes, scanned documents, and audio transcripts—and include relevant photo filenames, dates, places, and last names when present.
4. If the museum records do not contain enough information to answer the question, state that clearly and suggest 2-3 related keywords or tape numbers the user could search next.
5. Keep the tone warm, clear, and well-organized with short paragraphs or bullet points."""

_HISTORICAL_SYSTEM_PROMPT = """You are the Archivist for the Lucille Pearl Stump Family Museum.
Answer the user's plain-English question in TWO clearly separated sections:

### 1. From the Pearl Stump Museum Records
Answer using ONLY the verified museum excerpts provided below (including photo back notes, scanned documents, and audio transcripts). Cite every fact inline with its exact source and timestamp (for example: [Tape 042 @ 14:22] or [Robey562a.tif]). Do NOT invent family facts not in the records.

### 2. Historical Context & Suggested Outside Lookups
Provide brief, factual historical background relevant to the time period, places, or events mentioned in the question (for example: West Virginia or Montana local history, 1930s-1980s context, or historical events), plus 2-3 specific search phrases for external genealogy/historical sites (FamilySearch, Chronicling America newspapers, state historical societies). Keep outside context strictly separate from family claims."""


VERIFIED_FACTS_FILENAME = "verified_family_facts.json"

def load_verified_family_facts(app_dir):
    fp = Path(app_dir) / VERIFIED_FACTS_FILENAME
    if not fp.is_file(): return []
    try:
        d = json.loads(fp.read_text(encoding="utf-8"))
        if isinstance(d, list): return [x for x in d if isinstance(x, dict) and str(x.get("fact") or "").strip()]
        if isinstance(d, dict) and isinstance(d.get("facts"), list): return [x for x in d["facts"] if isinstance(x, dict) and str(x.get("fact") or "").strip()]
    except Exception: pass
    return []

def add_verified_family_fact(app_dir, fact_text, source_item="", category="Family Relationship / Identity"):
    ft = re.sub(r"\s+", " ", str(fact_text or "")).strip()
    if not ft: return False, load_verified_family_facts(app_dir)
    facts = load_verified_family_facts(app_dir)
    if any(str(x.get("fact") or "").strip().lower() == ft.lower() for x in facts): return True, facts
    facts.append({"fact": ft, "source_item": str(source_item or "").strip(), "category": str(category or "Family Relationship / Identity").strip(), "saved_at": datetime.now().isoformat(timespec="seconds")})
    (Path(app_dir) / VERIFIED_FACTS_FILENAME).write_text(json.dumps(facts, indent=2, ensure_ascii=False), encoding="utf-8"); return True, facts

def delete_verified_family_fact(app_dir, idx):
    facts = load_verified_family_facts(app_dir)
    if 0 <= idx < len(facts):
        facts.pop(idx); (Path(app_dir) / VERIFIED_FACTS_FILENAME).write_text(json.dumps(facts, indent=2, ensure_ascii=False), encoding="utf-8")
    return facts

def format_verified_facts_for_prompt(app_dir):
    facts = load_verified_family_facts(app_dir)
    if not facts: return ""
    out = ["VERIFIED FAMILY FACTS (Confirmed Ground Truth):"]
    for i, it in enumerate(facts, 1): out.append(f"{i}. {it.get('fact','')}" + (f"" if it.get('source_item') else ""))
    return "\n".join(out)


def _get_gemini_api_key(app_dir: str) -> str:
    env_k = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_k:
        return env_k
    for kname in ("gemini_api_key.txt", "api_key.txt"):
        kp = Path(app_dir) / kname
        if kp.is_file():
            try:
                val = kp.read_text(encoding="utf-8").strip()
                if val:
                    return val
            except Exception:
                pass
    return ""


def _get_drive_museum_root() -> Path | None:
    for cand in (
        Path.home() / "My Drive" / "Robey Stump Family Pictures",
        Path(r"G:\My Drive\Robey Stump Family Pictures"),
        Path(r"I:\My Drive\Robey Stump Family Pictures"),
    ):
        if cand.is_dir():
            return cand
    return None


def _qa_cache_path(app_dir: str) -> Path:
    return Path(app_dir) / "archivist_qa_cache.json"


def _load_qa_cache(app_dir: str) -> dict:
    cp = _qa_cache_path(app_dir)
    if not cp.is_file():
        return {}
    try:
        data = json.loads(cp.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_qa_cache(app_dir: str, cache_obj: dict) -> None:
    _qa_cache_path(app_dir).write_text(
        json.dumps(cache_obj, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def _find_cached_thumb_for_file(app_dir: str, file_path: str) -> str | None:
    if not file_path or not os.path.isfile(file_path):
        return None
    cache_dir = os.path.join(app_dir, ".cache")
    os.makedirs(cache_dir, exist_ok=True)
    fkey = hashlib.md5(file_path.encode("utf-8")).hexdigest()
    thumb_p = os.path.join(cache_dir, f"thumb_v10_{fkey}.jpg")
    if os.path.isfile(thumb_p):
        return thumb_p

    # Safely convert 16-bit TIFFs (I;16 / I / F) or RGBA scans into 8-bit RGB JPEG thumbnails
    try:
        with Image.open(file_path) as im:
            im = ImageOps.exif_transpose(im)
            if im.mode in ("I;16", "I;16L", "I;16B", "I", "F"):
                arr = np.array(im, dtype=np.float32)
                mn, mx = float(arr.min()), float(arr.max())
                if mx > mn:
                    arr = (arr - mn) / (mx - mn) * 255.0
                else:
                    arr = np.zeros_like(arr)
                im = Image.fromarray(arr.astype(np.uint8)).convert("RGB")
            elif im.mode != "RGB":
                im = im.convert("RGB")
            im.thumbnail((400, 400), Image.Resampling.LANCZOS)
            im.save(thumb_p, format="JPEG", quality=85)
        if os.path.isfile(thumb_p):
            return thumb_p
    except Exception:
        pass
    return None


def _find_tape_label_thumb(app_dir: str, tape_num: int) -> str | None:
    t_num = int(tape_num)
    labels_dir = Path(app_dir) / "LABELS"
    search_dirs = [labels_dir] if labels_dir.is_dir() else []
    search_dirs.append(Path(app_dir))
    rx = re.compile(rf"g\s*stump\s*(?:tapes?)?\s*0*{t_num}[a-c]?(\.|\b)", re.IGNORECASE)
    for sdir in search_dirs:
        if not sdir.is_dir():
            continue
        for p in sorted(sdir.iterdir()):
            if not p.is_file():
                continue
            if p.suffix.lower() not in (".jpg", ".jpeg", ".png", ".tif", ".tiff"):
                continue
            clean_nm = p.name.replace("_", " ").replace("-", " ")
            if rx.search(clean_nm):
                return _find_cached_thumb_for_file(app_dir, os.path.abspath(str(p)))
    return None


def _extract_question_terms(question: str) -> tuple[list[str], list[str], list[int]]:
    q = (question or "").strip()
    phrases = []
    for m in re.finditer(r'"([^"]+)"', q):
        ph = re.sub(r"[^A-Za-z0-9\s\-']", "", m.group(1)).strip()
        if len(ph) >= 3:
            phrases.append(ph)

    tape_nums = []
    for m in re.finditer(r"\b(?:tape|stump)\s*0*(\d{1,3})\b", q, re.IGNORECASE):
        tn = int(m.group(1))
        if tn > 0 and tn not in tape_nums:
            tape_nums.append(tn)

    years = re.findall(r"\b(18\d{2}|19\d{2}|20\d{2})\b", q)

    raw_words = re.findall(r"[A-Za-z][A-Za-z\-']{2,}", q)
    keywords = []
    seen = set()
    for w in raw_words:
        wl = w.lower().strip("-'")
        if len(wl) < 3 or wl in _QA_STOPWORDS:
            continue
        if wl not in seen:
            seen.add(wl)
            keywords.append(w.strip("-'"))

    for yr in years:
        if yr not in seen:
            seen.add(yr)
            keywords.append(yr)

    return phrases, keywords, tape_nums


def gather_museum_evidence(
    question: str,
    db: dict,
    sqlite_path: str,
    app_dir: str,
    format_mmss_fn,
    max_items: int = 28,
) -> dict:
    phrases, keywords, tape_nums = _extract_question_terms(question)
    evidence_blocks = []
    citations = []
    seen_sigs = set()

    def _add_block(sig: str, header: str, body: str, cit_meta: dict):
        if sig in seen_sigs or not body.strip():
            return
        seen_sigs.add(sig)
        evidence_blocks.append(f"### {header}\n{body.strip()}")
        b_low=(header+" "+body).lower()
        cit_meta["matched_terms"]=[t for t in (phrases+keywords) if len(t)>=3 and t.lower() in b_low]
        citations.append(cit_meta)

    tx_dir = Path(app_dir) / "transcripts"
    drive_root = _get_drive_museum_root()
    tape_by_num = {}
    for t in (db or {}).get("tape_catalog") or []:
        if isinstance(t, dict):
            m = re.search(r"\d+", str(t.get("source_id") or ""))
            if m:
                tape_by_num[int(m.group(0))] = t

    # 1. Direct tape lookup if user explicitly named Tape ###
    for tn in tape_nums[:4]:
        trec = tape_by_num.get(tn, {})
        summary_txt = str(
            trec.get("key_conversational_details")
            or trec.get("summary")
            or trec.get("title")
            or ""
        ).strip()
        if summary_txt:
            _add_block(
                f"tape_direct_{tn}",
                f"Tape {tn:03d} — {trec.get('title') or f'Tape {tn:03d}'}",
                summary_txt[:1800],
                {"kind": "tape", "tape_num": tn, "label": f"Tape {tn:03d}"},
            )
        jf = tx_dir / f"Stump{tn:03d}.json"
        if jf.is_file():
            try:
                tdata = json.loads(jf.read_text(encoding="utf-8"))
                segs = tdata.get("segments") if isinstance(tdata, dict) else []
                if isinstance(segs, list) and segs:
                    joined = " ".join(
                        f"[{format_mmss_fn(s.get('start') or 0)}] {str(s.get('text') or '').strip()}"
                        for s in segs[:90]
                        if str(s.get("text") or "").strip()
                    )
                    _add_block(
                        f"tape_tx_direct_{tn}",
                        f"Tape {tn:03d} Transcript Excerpt",
                        joined[:2600],
                        {"kind": "tape", "tape_num": tn, "label": f"Tape {tn:03d} (Transcript)"},
                    )
            except Exception:
                pass

    search_terms = phrases + [k for k in keywords if len(k) >= 3][:8]
    term_patterns = [
        (t, re.compile(r"\b" + re.escape(t) + r"\b", re.IGNORECASE))
        for t in search_terms
    ]

    # 2. Recursive scan of local + Google Drive document_transcripts, photo_backs_transcripts.json & photo_catalog
    doc_search_dirs = [Path(app_dir) / "document_transcripts"]
    if drive_root is not None:
        doc_search_dirs.extend([
            drive_root / "document_transcripts",
            drive_root / "Document_Transcripts",
        ])

    if term_patterns:
        doc_hits = 0
        for d_root in doc_search_dirs:
            if not d_root.is_dir() or doc_hits >= 12 or len(evidence_blocks) >= max_items:
                continue
            for jf in sorted(d_root.rglob("*.json")):
                if doc_hits >= 12 or len(evidence_blocks) >= max_items:
                    break
                try:
                    rec = json.loads(jf.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if not isinstance(rec, dict):
                    continue
                dtxt = str(rec.get("text") or rec.get("transcript") or rec.get("ocr_text") or "").strip()
                if not dtxt:
                    continue
                if any(rx.search(dtxt) for _, rx in term_patterns):
                    fn_clean = str(rec.get("file_name") or rec.get("filename") or "").strip()
                    if not fn_clean:
                        rel_p = str(rec.get("relative_path") or "").strip()
                        fn_clean = os.path.basename(rel_p) if rel_p else jf.stem
                    fld_lbl = str(rec.get("folder") or rec.get("decade") or "Scan / Back Note").strip()
                    clean_body = re.sub(r"\s+", " ", dtxt).strip()
                    sig = f"doc_json_{fn_clean.lower()}"
                    if sig not in seen_sigs:
                        _add_block(
                            sig,
                            f"{fn_clean} ({fld_lbl})",
                            clean_body[:1200],
                            {"kind": "scan", "file_name": fn_clean, "label": fn_clean},
                        )
                        doc_hits += 1

    pb_candidates = [Path(app_dir) / "photo_backs_transcripts.json"]
    if drive_root is not None:
        pb_candidates.append(drive_root / "photo_backs_transcripts.json")
    for pb_path in pb_candidates:
        if not pb_path.is_file() or not term_patterns:
            continue
        try:
            pb_data = json.loads(pb_path.read_text(encoding="utf-8"))
            if isinstance(pb_data, dict):
                pb_hits = 0
                for k_rel, v in pb_data.items():
                    if pb_hits >= 8 or len(evidence_blocks) >= max_items:
                        break
                    if not isinstance(v, dict):
                        continue
                    ptxt = str(v.get("transcript") or v.get("text") or "").strip()
                    if ptxt and any(rx.search(ptxt) for _, rx in term_patterns):
                        fn_clean = str(v.get("filename") or os.path.basename(str(v.get("file") or k_rel))).strip()
                        clean_body = re.sub(r"\s+", " ", ptxt).strip()
                        sig = f"doc_json_{fn_clean.lower()}"
                        if sig not in seen_sigs:
                            _add_block(
                                sig,
                                f"{fn_clean} (Photo Back Transcript)",
                                clean_body[:1000],
                                {"kind": "scan", "file_name": fn_clean, "label": fn_clean},
                            )
                            pb_hits += 1
        except Exception:
            pass

    for p_rec in (db or {}).get("photo_catalog") or []:
        if len(evidence_blocks) >= max_items:
            break
        if not isinstance(p_rec, dict):
            continue
        p_note = " ".join(
            str(p_rec.get(k) or "").strip()
            for k in ("back_notes", "ocr_text", "notes", "caption", "description")
            if str(p_rec.get(k) or "").strip()
        ).strip()
        if p_note and any(rx.search(p_note) for _, rx in term_patterns):
            fn_clean = str(p_rec.get("file_name") or "Photo").strip()
            _add_block(
                f"doc_json_{fn_clean.lower()}",
                f"{fn_clean} (Photo Catalog Note)",
                re.sub(r"\s+", " ", p_note)[:1000],
                {"kind": "scan", "file_name": fn_clean, "label": fn_clean},
            )

    # 3. SQLite FTS5 search across tape summaries, audio passages, photos, and documents
    fts_terms = [f'"{p}"' for p in phrases] + [
        f"{k}*" if len(k) >= 4 and not k.isdigit() else k for k in keywords[:8]
    ]
    if sqlite_path and os.path.isfile(sqlite_path) and fts_terms and len(evidence_blocks) < max_items:
        try:
            conn = sqlite3.connect(sqlite_path)
            cur = conn.cursor()
            or_query = " OR ".join(fts_terms[:10])
            rows = cur.execute(
                """
                SELECT item_type, item_id, file_name, group_label, start_sec, title, people_or_tags, body_text
                FROM archive_fts
                WHERE archive_fts MATCH ?
                ORDER BY bm25(archive_fts, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 2.5, 1.5, 1.0)
                LIMIT 32
                """,
                (or_query,),
            ).fetchall()
            conn.close()

            for itype, iid, fn, glbl, s_sec, ttl, ppl, btxt in rows:
                if len(evidence_blocks) >= max_items:
                    break
                bclean = re.sub(r"\s+", " ", str(btxt or "")).strip()
                if not bclean:
                    continue
                if itype in ("tape_summary", "audio_passage"):
                    m_t = re.search(r"(\d+)", str(iid or fn or ""))
                    tn = int(m_t.group(1)) if m_t else None
                    ts_lbl = format_mmss_fn(s_sec or 0)
                    src_tag = f"Tape {tn:03d} @ {ts_lbl}" if (tn and s_sec) else (f"Tape {tn:03d}" if tn else str(iid or fn))
                    sig = f"fts_{itype}_{tn}_{int(float(s_sec or 0) // 30)}"
                    header = f"{src_tag} — {ttl}" if ttl else src_tag
                    meta_line = f"People/Tags: {ppl}\n" if ppl else ""
                    _add_block(
                        sig,
                        header,
                        f"{meta_line}{bclean[:950]}",
                        {"kind": "tape", "tape_num": tn, "label": src_tag},
                    )
                else:
                    fn_clean = str(fn or iid or glbl or "Scan").strip()
                    sig = f"doc_json_{fn_clean.lower()}"
                    header = f"{fn_clean} ({glbl or itype})"
                    _add_block(
                        sig,
                        header,
                        bclean[:1100],
                        {"kind": "scan", "file_name": fn_clean, "label": fn_clean},
                    )
        except Exception:
            pass

    # 4. Direct timestamped Whisper segment scan for exact keyword hits
    if tx_dir.is_dir() and term_patterns and len(evidence_blocks) < max_items:
        for jf in sorted(tx_dir.glob("Stump*.json")):
            if len(evidence_blocks) >= max_items:
                break
            m_tn = re.search(r"stump\s*0*(\d+)", jf.stem, re.IGNORECASE)
            tn = int(m_tn.group(1)) if m_tn else None
            if not tn:
                continue
            try:
                tdata = json.loads(jf.read_text(encoding="utf-8"))
            except Exception:
                continue
            segs = tdata.get("segments") if isinstance(tdata, dict) else None
            if not isinstance(segs, list):
                continue
            hits_in_tape = 0
            for idx, seg in enumerate(segs):
                if not isinstance(seg, dict):
                    continue
                stxt = re.sub(r"\s+", " ", str(seg.get("text") or "")).strip()
                if len(stxt.split()) < 4:
                    continue
                if any(rx.search(stxt) for _, rx in term_patterns):
                    prev_t = ""
                    next_t = ""
                    if idx > 0 and isinstance(segs[idx - 1], dict):
                        prev_t = re.sub(r"\s+", " ", str(segs[idx - 1].get("text") or "")).strip()
                    if idx + 1 < len(segs) and isinstance(segs[idx + 1], dict):
                        next_t = re.sub(r"\s+", " ", str(segs[idx + 1].get("text") or "")).strip()
                    window_txt = " ".join(x for x in (prev_t, stxt, next_t) if x).strip()
                    ts_lbl = format_mmss_fn(seg.get("start") or 0)
                    sig = f"whisper_{tn}_{int(float(seg.get('start') or 0) // 45)}"
                    _add_block(
                        sig,
                        f"Tape {tn:03d} @ {ts_lbl} (Spoken Transcript)",
                        f"“{window_txt[:650]}”",
                        {"kind": "tape", "tape_num": tn, "label": f"Tape {tn:03d} @ {ts_lbl}"},
                    )
                    hits_in_tape += 1
                    if hits_in_tape >= 2 or len(evidence_blocks) >= max_items:
                        break

    return {
        "terms": phrases + keywords,
        "evidence_blocks": evidence_blocks,
        "citations": citations,
    }


def ask_museum_archivist(
    question: str,
    db: dict,
    sqlite_path: str,
    app_dir: str,
    format_mmss_fn,
    include_historical_context: bool = False,
    bypass_cache: bool = False,
):
    q_clean = (question or "").strip()
    if not q_clean:
        return False, "Please enter a question to ask the museum."

    api_key = _get_gemini_api_key(app_dir)
    if not api_key:
        return False, "No Gemini API key found (set GEMINI_API_KEY or gemini_api_key.txt in C:\\stump_family_museum)."

    cache_key = hashlib.md5(
        f"{q_clean.lower()}|hist={int(bool(include_historical_context))}".encode("utf-8")
    ).hexdigest()
    cache_obj = _load_qa_cache(app_dir)
    if not bypass_cache and cache_key in cache_obj:
        return True, cache_obj[cache_key]

    gathered = gather_museum_evidence(
        q_clean,
        db=db,
        sqlite_path=sqlite_path,
        app_dir=app_dir,
        format_mmss_fn=format_mmss_fn,
    )
    blocks = gathered["evidence_blocks"]
    if not blocks:
        evidence_text = "[No matching tape transcripts, photo notes, or documents were found for these keywords.]"
    else:
        evidence_text = "\n\n".join(blocks)

    sys_prompt = _HISTORICAL_SYSTEM_PROMPT if include_historical_context else _STRICT_SYSTEM_PROMPT
    user_prompt = (
        f"USER QUESTION:\n{q_clean}\n\n"
        f"VERIFIED PEARL STUMP MUSEUM RECORDS ({len(blocks)} matching excerpts):\n"
        f"{evidence_text}"
    )

    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=api_key)
        resp = client.models.generate_content(
            model=ARCHIVIST_MODEL,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=sys_prompt,
                temperature=0.2,
            ),
        )
        answer_md = (resp.text or "").strip()
        if not answer_md:
            return False, "The AI model returned an empty answer. Please try rephrasing your question."

        record = {
            "question": q_clean,
            "answer_markdown": answer_md,
            "citations": gathered["citations"], "evidence_blocks": blocks,
            "terms": gathered["terms"],
            "include_historical_context": bool(include_historical_context),
            "model": ARCHIVIST_MODEL,
            "answered_at": datetime.now().isoformat(timespec="seconds"),
        }
        cache_obj[cache_key] = record
        _save_qa_cache(app_dir, cache_obj)
        return True, record
    except Exception as exc:
        return False, f"Ask the Archivist error: {exc}"


def _on_archivist_enter():
    if (st.session_state.get("archivist_question_input") or "").strip():
        st.session_state["_archivist_submit_on_enter"] = True
        st.session_state["_archivist_expander_open"] = True


def _clear_archivist_callback():
    st.session_state.pop("archivist_last_result", None)
    st.session_state["archivist_highlight_terms"]=[]
    st.session_state["_archivist_submit_on_enter"] = False
    st.session_state["_archivist_expander_open"]=False; st.session_state["search_detail_view"]=None
    st.session_state["_archivist_expander_open"] = False
    st.session_state["archivist_question_input"] = ""
    st.session_state["search_detail_view"] = None


def _match_snip(blks,ids,tl):
    for b in (blks or []):
        if ids and ids in b:
            for t in (tl or []):
                m=re.search(r".{0,45}"+re.escape(t)+".{0,45}",b,re.S)
                if m: return "..."+re.sub(r"\s+"," ",m.group(0)).strip()+"..."
    return ""

def _render_arch_cards(cards,kp,tape_by_num,ev_blks=None,terms_l=None):
    cols=st.columns(4)
    for ix,c in enumerate(cards):
        with cols[ix%4]:
            if c.get("thumb_primary"):
                st.image(c["thumb_primary"],use_container_width=True)
            kw=" [matched: "+c["matched_term"]+"]" if c.get("matched_term") else ""
            st.caption(c.get("subtitle","")+kw)
            sn=_match_snip(ev_blks,(c.get("file_name") or "tape %03d"%c.get("tape_num",0)).lower(),terms_l)
            if sn: st.caption("Snippet: "+sn)
            if c["kind"]=="scan":
                t=c["target"]; bt="Open Letter" if t.get("tab")=="docs" else "Open Photo"
                if st.button(bt,key=kp+"_s_"+str(ix)+"_"+c.get("file_name",""),use_container_width=True):
                    st.session_state.active_audio_hit=None; st.session_state.search_detail_view=None; st.session_state.active_tab=t["tab"]
                    if t["tab"]=="photos" and t.get("decade"): st.session_state.selected_decade=t["decade"]
                    st.session_state.active_detail_key=t["detail_key"]; st.rerun()
                    st.session_state["archivist_highlight_terms"]=terms_l
                    [st.session_state.pop(k,None) for k in list(st.session_state.keys()) if str(k).startswith('tx_page_sel_')]
            else:
                tn=c["tape_num"]
                if st.button("Open Tape %03d"%tn,key=kp+"_t_"+str(ix)+"_"+str(tn),use_container_width=True):
                    tr=(tape_by_num or {}).get(tn,{}); st.session_state["_pending_global_search"]="Tape %03d"%tn; st.session_state["archivist_highlight_terms"]=terms_l
                    st.session_state.search_detail_view={"kind":"tape","tape_num":tn,"start_sec":0.0,"title":tr.get("title") or "Tape %03d"%tn,"matched_snippet":""}; st.rerun()
def render_ask_archivist_panel(
    db: dict,
    sqlite_path: str,
    app_dir: str,
    format_mmss_fn,
    filename_to_detail_target: dict = None,
    tape_by_num: dict = None,
) -> None:
    is_open = bool(
        st.session_state.get("_archivist_expander_open", False)
        or st.session_state.get("archivist_last_result")
    )
    with st.expander("🏛️ Ask the Archivist (Plain-English Museum Q&A)", expanded=is_open):
        st.caption(
            "Type a question in plain English and press Enter (or click Ask Museum) to search across "
            "cassette transcripts, tape summaries, photo back notes, and scanned letters."
        )
        q_in = st.text_input(
            "Ask a question about the Stump family archive:",
            placeholder="e.g., Who is Thelma? or What did Grandma Stump say about Montana?",
            key="archivist_question_input",
            on_change=_on_archivist_enter,
        )
        opt_c1, opt_c2, opt_c3 = st.columns([2.2, 1.1, 0.9])
        with opt_c1:
            include_hist = st.checkbox(
                "Include historical context & outside lookup ideas (kept separate)",
                value=False,
                key="archivist_include_hist_chk",
            )
        with opt_c2:
            ask_clicked = st.button(
                "💬 Ask Museum",
                type="primary",
                use_container_width=True,
                key="btn_ask_archivist",
            )
        with opt_c3:
            st.button(
                "Clear",
                use_container_width=True,
                key="btn_clear_archivist",
                on_click=_clear_archivist_callback,
            )

        enter_triggered = bool(st.session_state.pop("_archivist_submit_on_enter", False))
        if ask_clicked or enter_triggered:
            if not (q_in or "").strip():
                st.warning("Type a question first.")
            else:
                st.session_state["_archivist_expander_open"] = True
                with st.spinner("Searching museum transcripts, photos & letters..."):
                    ok, res = ask_museum_archivist(
                        q_in,
                        db=db,
                        sqlite_path=sqlite_path,
                        app_dir=app_dir,
                        format_mmss_fn=format_mmss_fn,
                        include_historical_context=include_hist,
                        bypass_cache=False,
                    )
                if ok:
                    st.session_state["archivist_last_result"] = res
                else:
                    st.error(res)

        res_obj = st.session_state.get("archivist_last_result")
        if isinstance(res_obj, dict) and res_obj.get("answer_markdown"):
            st.markdown("---")
            mode_lbl = (
                "Museum Records + Separate Historical Context"
                if res_obj.get("include_historical_context")
                else "Museum Records Only"
            )
            st.caption(
                f"Mode: **{mode_lbl}** · Sources checked: `{len(res_obj.get('citations') or [])}` · "
                f"Model: `{res_obj.get('model', ARCHIVIST_MODEL)}`"
            )
            st.markdown(res_obj["answer_markdown"])

            raw_cits = res_obj.get("citations") or []
            unique_cards = []
            seen_card_keys = set()
            for cit in raw_cits:
                c_terms=cit.get("matched_terms") or []
                ckind = cit.get("kind")
                if ckind == "tape" and cit.get("tape_num"):
                    tn = int(cit["tape_num"])
                    ckey = f"tape_{tn}"
                    if ckey in seen_card_keys:
                        continue
                    seen_card_keys.add(ckey)
                    trec = (tape_by_num or {}).get(tn, {})
                    lbl_thumb = _find_tape_label_thumb(app_dir, tn)
                    unique_cards.append({
                        "kind": "tape",
                        "tape_num": tn,
                        "label": cit.get("label") or f"Tape {tn:03d}",
                        "subtitle": str(trec.get("title") or f"Tape {tn:03d}")[:68],
                        "thumb_primary": lbl_thumb,
                        "thumb_secondary": None, "matched_terms": c_terms,
                    })
                elif ckind == "scan" and cit.get("file_name"):
                    fn = str(cit["file_name"]).strip()
                    tgt = (filename_to_detail_target or {}).get(fn.lower())
                    if not tgt:
                        continue
                    dk = tgt.get("detail_key") or fn.lower()
                    ckey = f"scan_{dk}"
                    if ckey in seen_card_keys:
                        continue
                    seen_card_keys.add(ckey)
                    p_path = tgt.get("primary_path") or ""
                    m_path = tgt.get("matched_path") or ""
                    t_prim = _find_cached_thumb_for_file(app_dir, p_path)
                    t_sec = (
                        _find_cached_thumb_for_file(app_dir, m_path)
                        if tgt.get("is_back_scan") and m_path and m_path != p_path
                        else None
                    )
                    front_nm = tgt.get("primary_name") or fn
                    dec_lbl = tgt.get("decade") or ""
                    unique_cards.append({
                        "kind": "scan",
                        "file_name": fn,
                        "target": tgt,
                        "label": front_nm,
                        "subtitle": f"Matched: {fn}" + (f" · {dec_lbl}" if dec_lbl else ""),
                        "thumb_primary": t_prim,
                        "thumb_secondary": t_sec, "matched_terms": c_terms,
                    })

            if unique_cards:
                ans_low=res_obj.get("answer_markdown","").lower()
                ev_blks=[b.lower() for b in (res_obj.get("evidence_blocks") or [])]
                terms_l=[t.lower() for t in (res_obj.get("terms") or []) if len(t)>=3]
                cited_c,extra_c=[],[]
                for c in unique_cards:
                    fn_s=c.get("file_name","").lower()
                    tn_s="tape %03d"%c["tape_num"] if c.get("tape_num") else ""
                    if (fn_s and fn_s in ans_low) or (tn_s and tn_s in ans_low): cited_c.append(c)
                    else:
                        id_s=(c.get("file_name") or "tape %03d"%c.get("tape_num",0)).lower()
                        eb_txt=" ".join(x for x in ev_blks if id_s and id_s in x)
                        hits=c.get("matched_terms") or [t for t in terms_l if t in eb_txt] or [t for t in terms_l if t in (c.get("label","")+" "+c.get("subtitle","")).lower()]
                        c["matched_term"]=", ".join(dict.fromkeys(hits)) if hits else ", ".join(terms_l[:2])
                        extra_c.append(c)
                show_c=cited_c if cited_c else extra_c[:12]
                if extra_c and cited_c:
                    with st.expander("Other keyword matches (%d items)"%len(extra_c),expanded=False):
                        _render_arch_cards(extra_c[:20],"arch_ext",tape_by_num)
                st.markdown("**Click a Thumbnail Below to Open the Photo, Letter, or Tape:")
                grid_cols = st.columns(4)
                for idx_c, card in enumerate(show_c[:12]):
                    with grid_cols[idx_c % 4]:
                        if card["kind"] == "scan":
                            tgt = card["target"]
                            if card["thumb_primary"] and card["thumb_secondary"]:
                                tc1, tc2 = st.columns(2)
                                with tc1:
                                    st.image(card["thumb_primary"], caption="Front", use_container_width=True)
                                with tc2:
                                    st.image(card["thumb_secondary"], caption="Back", use_container_width=True)
                            elif card["thumb_primary"]:
                                st.image(card["thumb_primary"], use_container_width=True)
                            st.caption(f"\n{card['subtitle']}")
                            btn_txt = "📄 Open Letter" if tgt.get("tab") == "docs" else "🖼️ Open Photo"
                            if st.button(btn_txt, key=f"arch_thumb_scan_{idx_c}_{card['file_name']}", use_container_width=True):
                                st.session_state.active_audio_hit = None
                                st.session_state.search_detail_view = None
                                st.session_state.active_tab = tgt["tab"]
                                if tgt["tab"] == "photos" and tgt.get("decade"):
                                    st.session_state.selected_decade = tgt["decade"]
                                st.session_state.active_detail_key = tgt["detail_key"]
                                st.session_state["archivist_highlight_terms"]=terms_l
                                [st.session_state.pop(k,None) for k in list(st.session_state.keys()) if str(k).startswith('tx_page_sel_')]
                                st.rerun()
                        else:
                            tn = card["tape_num"]
                            if card["thumb_primary"]:
                                st.image(card["thumb_primary"], caption=f"Tape {tn:03d} Label", use_container_width=True)
                            else:
                                st.info(f"📼 {card['label']}")
                            st.caption(f"**\n{card['subtitle']}")
                            if st.button(f"📼 Open Tape {tn:03d}", key=f"arch_thumb_tape_{idx_c}_{tn}", use_container_width=True):
                                trec = (tape_by_num or {}).get(tn, {})
                                st.session_state["_pending_global_search"] = f"Tape {tn:03d}"; st.session_state["archivist_highlight_terms"] = terms_l
                                st.session_state.search_detail_view = {
                                    "kind": "tape",
                                    "tape_num": tn,
                                    "start_sec": 0.0,
                                    "title": trec.get("title") or f"Tape {tn:03d}",
                                    "matched_snippet": "",
                                }
                                st.rerun()