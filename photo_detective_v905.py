import io
import json
import os
import re
import sqlite3
import urllib.parse
from datetime import datetime
from pathlib import Path

import streamlit as st
from PIL import Image

PHOTO_DETECTIVE_MODEL = "gemini-3.8-flash"

_PHOTO_DET_STOPWORDS = {
    "The", "This", "That", "These", "Those", "Taken", "After", "Before",
    "Left", "Right", "Row", "Back", "Front", "Top", "Bottom", "Side",
    "With", "From", "Into", "Near", "Over", "Under", "She", "He", "They",
    "Her", "His", "Our", "Your", "Them", "Their", "Its", "We", "You", "Me",
    "April", "June", "July", "May", "March", "August", "October", "November",
    "December", "January", "February", "Sat", "Sun", "Mon", "Tue", "Wed",
    "Thu", "Fri", "Polaroid", "Speed", "Type", "Photo", "Picture", "Place",
    "House", "Yard", "School", "Class", "Group", "Aide", "Teacher",
}

_KEYWORD_PROMPT = (
    "Examine this historical family photograph and return ONLY a JSON array of 5 to 7 "
    "concrete lowercase search terms (1-2 words each) for physical objects, attire, "
    "vehicles, buildings, terrain, or settings visible. Do NOT guess names or exact dates. "
    'Example: ["pickup truck", "porch", "eyeglasses", "pine trees"]'
)

_SYNTHESIS_PROMPT_TMPL = """You are a careful historical photo analyst and genealogical research assistant for the Lucille Pearl Stump Family Museum.
Examine ONLY what is physically visible in this photograph and compare it carefully against the verified local archive & audio transcript excerpts below.
Do NOT invent names, exact dates, or stories not supported by visual evidence or the provided archive excerpts.
Only mention audio transcripts or archive records if they genuinely relate to this photograph—do NOT list unrelated transcripts just to say they do not match.

VERIFIED LOCAL ARCHIVE & TRANSCRIPT EXCERPTS:
{archive_context}

Provide a concise, well-structured 4-part analysis:
1. **Estimated Timeframe & Confidence:** Realistic year range (e.g., ~1970-1975) and confidence level (Low / Medium / High), grounded in visible attire, hairstyles, eyewear, vehicles, print paper/borders, and any matching archive/transcript clues. Remember the newest manufactured item sets the earliest possible date.
2. **Fashion, Objects & Setting Clues:** Concrete visual details of clothing, accessories, vehicles, architecture, interior items, or terrain. Clearly separate observed details from geographic possibilities.
3. **Group Dynamics & Disposition:** Observable posture, expressions, camera engagement, and spatial grouping without psychological speculation.
4. **Oral History & Genealogy Leads:** Only relevant connections supported by the notes or directly matching excerpts (if none are directly relevant, say so briefly), plus 3 concrete follow-up steps (tapes to check, records to search, or family questions)."""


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


def _cache_path(app_dir: str) -> Path:
    return Path(app_dir) / "photo_ai_clues.json"


def _load_clues_cache(app_dir: str) -> dict:
    cp = _cache_path(app_dir)
    if not cp.is_file():
        return {}
    try:
        data = json.loads(cp.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_clues_cache(app_dir: str, cache_obj: dict) -> None:
    _cache_path(app_dir).write_text(
        json.dumps(cache_obj, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def _quote_dedup_key(txt: str) -> str:
    words = re.findall(r"[a-z0-9]+", (txt or "").lower())
    return " ".join(words[:14])


def _search_transcript_jsons(app_dir: str, terms: list, format_mmss_fn, limit: int = 6) -> list:
    tx_dir = Path(app_dir) / "transcripts"
    if not tx_dir.is_dir() or not terms:
        return []
    patterns = []
    for t in terms:
        tc = re.sub(r"[^A-Za-z0-9\s\-']", "", str(t or "")).strip()
        if len(tc) >= 3:
            patterns.append((tc, re.compile(r"\b" + re.escape(tc) + r"\b", re.IGNORECASE)))
    if not patterns:
        return []

    hits = []
    seen = set()
    for jf in sorted(tx_dir.glob("Stump*.json")):
        try:
            data = json.loads(jf.read_text(encoding="utf-8"))
        except Exception:
            continue
        segs = data.get("segments") if isinstance(data, dict) else None
        if not isinstance(segs, list):
            continue
        for idx, seg in enumerate(segs):
            if not isinstance(seg, dict):
                continue
            stxt = re.sub(r"\s+", " ", str(seg.get("text") or "")).strip()
            if len(stxt.split()) < 4:
                continue
            matched = [lbl for lbl, rx in patterns if rx.search(stxt)]
            if not matched:
                continue
            prev_t = ""
            if idx > 0 and isinstance(segs[idx - 1], dict):
                prev_t = re.sub(r"\s+", " ", str(segs[idx - 1].get("text") or "")).strip()
            quote_txt = (prev_t + " " + stxt).strip() if prev_t and len(stxt.split()) < 10 else stxt
            qkey = _quote_dedup_key(quote_txt)
            if not qkey or qkey in seen:
                continue
            seen.add(qkey)
            ts_lbl = format_mmss_fn(seg.get("start") or 0)
            hits.append(f"[{jf.stem} @ {ts_lbl}] ({', '.join(matched[:3])}): “{quote_txt[:220]}”")
            if len(hits) >= limit:
                return hits
    return hits


def _search_sqlite_fts(sqlite_path: str, terms: list, format_mmss_fn, limit: int = 5) -> list:
    if not sqlite_path or not os.path.isfile(sqlite_path) or not terms:
        return []
    clean_terms = []
    for t in terms:
        tc = re.sub(r"[^A-Za-z0-9\s\-']", "", str(t or "")).strip()
        if len(tc) >= 3 and tc not in clean_terms:
            clean_terms.append(tc)
    if not clean_terms:
        return []

    hits = []
    seen = set()
    try:
        conn = sqlite3.connect(sqlite_path)
        cur = conn.cursor()
        for term in clean_terms[:6]:
            try:
                rows = cur.execute(
                    "SELECT item_type, item_id, file_name, start_sec, title, body_text "
                    "FROM archive_fts WHERE archive_fts MATCH ? LIMIT 4",
                    (f'"{term}"',),
                ).fetchall()
            except sqlite3.Error:
                continue
            for itype, iid, fn, s_sec, _ttl, btxt in rows:
                bclean = re.sub(r"\s+", " ", str(btxt or "")).strip()
                if not bclean:
                    continue
                sig = (str(iid or fn), _quote_dedup_key(bclean))
                if sig in seen:
                    continue
                seen.add(sig)
                src_lbl = str(iid or fn or itype)
                if itype in ("tape_summary", "audio_passage") and s_sec:
                    src_lbl = f"{src_lbl} @ {format_mmss_fn(s_sec)}"
                hits.append(f"[{src_lbl}] (matched '{term}'): “{bclean[:200]}”")
                if len(hits) >= limit:
                    conn.close()
                    return hits
        conn.close()
    except Exception:
        pass
    return hits


def gather_photo_archive_context(
    group: dict,
    db: dict,
    doc_transcript_lookup: dict,
    photo_ocr_lookup: dict,
    sqlite_path: str,
    app_dir: str,
    format_mmss_fn,
    extra_terms=None,
) -> dict:
    primary = (group or {}).get("primary") or {}
    pf = str(primary.get("file_name") or "").strip()
    subfolder = str(primary.get("subfolder") or "").strip()
    stem = os.path.splitext(pf)[0]

    m_num = re.match(r"^([A-Za-z]+)(\d+)", stem)
    prefix_l = m_num.group(1).lower() if m_num else ""
    num_val = int(m_num.group(2)) if m_num else None

    neighbors = []
    neighbor_notes = []
    current_notes = []
    for p_rec in (db or {}).get("photo_catalog") or []:
        if not isinstance(p_rec, dict):
            continue
        pfn = str(p_rec.get("file_name") or "").strip()
        note_txt = " ".join(
            str(p_rec.get(k) or "").strip()
            for k in ("back_notes", "ocr_text", "notes")
            if str(p_rec.get(k) or "").strip()
        ).strip()
        if pfn.lower() == pf.lower():
            if note_txt:
                current_notes.append(note_txt)
        elif prefix_l and num_val is not None:
            m2 = re.match(r"^([A-Za-z]+)(\d+)", os.path.splitext(pfn)[0])
            if m2 and m2.group(1).lower() == prefix_l:
                n2 = int(m2.group(2))
                if abs(n2 - num_val) <= 2:
                    neighbors.append((n2, pfn, note_txt))
                    if note_txt:
                        neighbor_notes.append(note_txt)

    for _, s_rec in sorted(((group or {}).get("suffixes") or {}).items()):
        sfn = str((s_rec or {}).get("file_name") or "").strip()
        stx = str((doc_transcript_lookup or {}).get(sfn.lower()) or (photo_ocr_lookup or {}).get(sfn.lower()) or "").strip()
        if stx and stx not in current_notes:
            current_notes.append(stx)

    front_tx = str((doc_transcript_lookup or {}).get(pf.lower()) or (photo_ocr_lookup or {}).get(pf.lower()) or "").strip()
    if front_tx and front_tx not in current_notes:
        current_notes.append(front_tx)

    combined_notes = " ".join(current_notes + neighbor_notes)
    extracted_names = sorted(
        {
            w
            for w in re.findall(r"\b[A-Z][a-z]{3,}\b", combined_notes)
            if w not in _PHOTO_DET_STOPWORDS
        }
    )

    specific_names = [
        n for n in extracted_names
        if n.strip().lower() not in [
            "blouse", "boots", "cap", "caps", "car", "cars", "chair", "coat", "coats",
            "door", "doors", "dress", "dresses", "eyeglasses", "flowers", "glasses",
            "grass", "group", "hat", "hats", "house", "jacket", "jackets", "overalls",
            "pants", "photo", "photos", "picture", "pictures", "porch", "portrait",
            "portraits", "ring", "room", "shirt", "shirts", "shoe", "shoes", "skirt",
            "skirts", "suit", "suits", "sweater", "table", "tree", "trees", "trousers",
            "truck", "trucks", "wall", "walls", "watch", "window", "windows", "yard",
        ]
    ]
    transcript_quotes = _search_transcript_jsons(app_dir, specific_names, format_mmss_fn, limit=5) if specific_names else []
    sqlite_hits = _search_sqlite_fts(sqlite_path, specific_names, format_mmss_fn, limit=4) if specific_names else []

    neighbors.sort(key=lambda x: (x[0], x[1].lower()))
    neighbor_summary = [
        f"{nfn}: {nnote[:130] if nnote else '[no note on file]'}"
        for _, nfn, nnote in neighbors[:5]
    ]

    return {
        "file_name": pf,
        "subfolder": subfolder,
        "current_notes": current_notes,
        "neighbor_summary": neighbor_summary,
        "extracted_names": extracted_names,
        "transcript_quotes": transcript_quotes,
        "sqlite_hits": sqlite_hits,
    }


def _load_verified_facts_lines(app_dir):
    fp = Path(app_dir) / "verified_family_facts.json"
    if not fp.is_file(): return []
    try:
        import json as _j
        raw = _j.loads(fp.read_text(encoding="utf-8"))
        items = raw if isinstance(raw, list) else (raw.get("facts") if isinstance(raw, dict) else [])
        return [str(x.get("fact") or "").strip() for x in (items or []) if isinstance(x, dict) and str(x.get("fact") or "").strip()]
    except Exception: return []


def _build_archive_context_text(ctx_data: dict, visual_terms=None) -> str:
    lines = [
        f"- Photo File: {ctx_data.get('file_name') or 'Unknown'} (Folder: {ctx_data.get('subfolder') or 'Unknown'})",
        "- Known Back / OCR Notes: " + (" | ".join(ctx_data.get("current_notes") or []) or "[None on file]"),
    ]
    if ctx_data.get("neighbor_summary"):
        lines.append("- Adjacent Scans (-2 to +2):")
        for ns in ctx_data["neighbor_summary"]:
            lines.append(f"  * {ns}")
    if ctx_data.get("extracted_names"):
        lines.append("- Candidate Names / Places in Notes: " + ", ".join(ctx_data["extracted_names"]))
    if visual_terms:
        lines.append("- Visual Clues Looked Up: " + ", ".join(visual_terms))
    if ctx_data.get("transcript_quotes"):
        lines.append("- Timestamped Audio Transcript Quotes:")
        for tq in ctx_data["transcript_quotes"]:
            lines.append(f"  * {tq}")
    if ctx_data.get("sqlite_hits"):
        lines.append("- Search Index Matches:")
        for sh in ctx_data["sqlite_hits"]:
            lines.append(f"  * {sh}")
    if not ctx_data.get("transcript_quotes") and not ctx_data.get("sqlite_hits"):
        lines.append("- Audio / Archive Matches: None directly matched yet (rely on visual & note evidence).")
    _vf = _load_verified_facts_lines(str(Path(__file__).resolve().parent))
    if _vf: lines.append("- Verified Family Facts: " + " ; ".join(_vf[:12]))
    return "\n".join(lines)


def run_photo_detective_ai(
    group: dict,
    db: dict,
    doc_transcript_lookup: dict,
    photo_ocr_lookup: dict,
    sqlite_path: str,
    app_dir: str,
    format_mmss_fn,
    get_safe_display_image_fn,
):
    primary = (group or {}).get("primary") or {}
    img_path = str(primary.get("full_path") or "").strip()
    if not img_path or not os.path.isfile(img_path):
        return False, "Photo file not found on disk."

    api_key = _get_gemini_api_key(app_dir)
    if not api_key:
        return False, "No Gemini API key found (set GEMINI_API_KEY or gemini_api_key.txt). Use the Local Archive & Transcript Cross-Reference above."

    try:
        from google import genai
        from google.genai import types
    except Exception as exc:
        return False, f"Google GenAI SDK unavailable ({exc})."

    try:
        pil_img = get_safe_display_image_fn(img_path)
        if isinstance(pil_img, str):
            pil_img = Image.open(img_path)
        if pil_img.mode != "RGB":
            pil_img = pil_img.convert("RGB")
        pil_img.thumbnail((1400, 1400), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        pil_img.save(buf, format="JPEG", quality=90, optimize=True)
        img_part = types.Part.from_bytes(data=buf.getvalue(), mime_type="image/jpeg")

        client = genai.Client(api_key=api_key)

        visual_terms = []
        try:
            kw_resp = client.models.generate_content(
                model=PHOTO_DETECTIVE_MODEL,
                contents=[img_part, _KEYWORD_PROMPT],
                config=types.GenerateContentConfig(temperature=0.1),
            )
            m_arr = re.search(r"\[.*\]", (kw_resp.text or "").strip(), flags=re.DOTALL)
            if m_arr:
                parsed_kw = json.loads(m_arr.group(0))
                if isinstance(parsed_kw, list):
                    visual_terms = [str(x).strip() for x in parsed_kw if isinstance(x, str) and len(x.strip()) >= 3][:7]
        except Exception:
            visual_terms = []

        ctx_data = gather_photo_archive_context(
            group,
            db=db,
            doc_transcript_lookup=doc_transcript_lookup,
            photo_ocr_lookup=photo_ocr_lookup,
            sqlite_path=sqlite_path,
            app_dir=app_dir,
            format_mmss_fn=format_mmss_fn,
            extra_terms=visual_terms,
        )
        archive_ctx_text = _build_archive_context_text(ctx_data, visual_terms=visual_terms)
        full_prompt = _SYNTHESIS_PROMPT_TMPL.format(archive_context=archive_ctx_text)

        syn_resp = client.models.generate_content(
            model=PHOTO_DETECTIVE_MODEL,
            contents=[img_part, full_prompt],
            config=types.GenerateContentConfig(temperature=0.2),
        )
        analysis_md = (syn_resp.text or "").strip()
        if not analysis_md:
            return False, "Model returned an empty response."

        cache_obj = _load_clues_cache(app_dir)
        cache_key = str(primary.get("file_name") or "").lower()
        cache_obj[cache_key] = {
            "file_name": primary.get("file_name", ""),
            "analyzed_at": datetime.now().isoformat(timespec="seconds"),
            "model": PHOTO_DETECTIVE_MODEL,
            "visual_terms": visual_terms,
            "archive_context_summary": archive_ctx_text,
            "analysis_markdown": analysis_md,
        }
        _save_clues_cache(app_dir, cache_obj)
        return True, cache_obj[cache_key]
    except Exception as exc:
        return False, f"AI analysis error: {exc}"


def _next_panel_seq() -> int:
    seq = 1
    try:
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        ctx = get_script_run_ctx()
        if ctx is not None:
            seq = getattr(ctx, "_pd_panel_seq", 0) + 1
            setattr(ctx, "_pd_panel_seq", seq)
            return seq
    except Exception:
        pass
    seq = int(st.session_state.get("_pd_panel_seq_fallback", 0)) + 1
    st.session_state["_pd_panel_seq_fallback"] = seq
    return seq


def render_photo_detective_panel(
    group: dict,
    db: dict,
    doc_transcript_lookup: dict,
    photo_ocr_lookup: dict,
    sqlite_path: str,
    app_dir: str,
    format_mmss_fn,
    get_safe_display_image_fn,
    item_label: str = "Photo",
) -> None:
    primary = (group or {}).get("primary") or {}
    pf = str(primary.get("file_name") or "").strip()
    if not pf:
        return

    pseq = _next_panel_seq()
    ukey = f"{pf}_{item_label}_{pseq}"

    with st.expander(f"🕵️ Photo Detective, Transcripts & Genealogy Clues ({pf})", expanded=False):
        ctx_data = gather_photo_archive_context(
            group,
            db=db,
            doc_transcript_lookup=doc_transcript_lookup,
            photo_ocr_lookup=photo_ocr_lookup,
            sqlite_path=sqlite_path,
            app_dir=app_dir,
            format_mmss_fn=format_mmss_fn,
        )
        st.markdown("#### 📚 Local Archive & Audio Transcript Cross-Reference (Instant)")
        if ctx_data.get("current_notes"):
            st.markdown("**Recorded Back / OCR Notes:** " + " · ".join(ctx_data["current_notes"]))
        else:
            st.caption("No back or OCR note recorded yet for this scan.")

        if ctx_data.get("neighbor_summary"):
            st.markdown("**Adjacent Scans (-2 to +2):**")
            for ns in ctx_data["neighbor_summary"]:
                st.caption(f"• {ns}")

        if ctx_data.get("transcript_quotes"):
            st.markdown("**Matching Audio Transcript Quotes:**")
            for tq in ctx_data["transcript_quotes"]:
                st.caption(f"• {tq}")
        elif ctx_data.get("sqlite_hits"):
            st.markdown("**Matching Search Index Entries:**")
            for sh in ctx_data["sqlite_hits"]:
                st.caption(f"• {sh}")

        st.markdown("#### 🔎 Genealogy Record Search")
        st.caption(
            "For further research, enter the known name and any location, year, or family clues you have. "
            "Search links below will populate automatically for one-click lookup."
        )
        gn_c1, gn_c2, gn_c3 = st.columns(3)
        with gn_c1:
            st.markdown("**First Name**")
            in_first = st.text_input(
                "First Name",
                value="",
                placeholder="e.g., Daisy",
                key=f"gen_fn_{ukey}",
                label_visibility="collapsed",
            )
        with gn_c2:
            st.markdown("**Middle Name**")
            in_mid = st.text_input(
                "Middle Name",
                value="",
                placeholder="Optional",
                key=f"gen_mn_{ukey}",
                label_visibility="collapsed",
            )
        with gn_c3:
            st.markdown("**Last Name**")
            in_last = st.text_input(
                "Last Name",
                value="",
                placeholder="e.g., Sheltman",
                key=f"gen_ln_{ukey}",
                label_visibility="collapsed",
            )

        st.markdown("**Other Information (Location, Year, Spouse, etc.)**")
        in_extra = st.text_input(
            "Other Information",
            value="",
            placeholder="e.g., Fairmont West Virginia 1918 Paul",
            key=f"gen_extra_{ukey}",
            label_visibility="collapsed",
        )

        name_parts = [p.strip() for p in (in_first, in_mid, in_last) if p and p.strip()]
        full_n = " ".join(name_parts)
        extra_n = (in_extra or "").strip()

        if full_n or extra_n:
            q_broad = f"{full_n} {extra_n}".strip()
            g_url = "https://www.google.com/search?q=" + urllib.parse.quote(f"{q_broad} genealogy OR obituary OR cemetery")

            fg_params = {}
            if in_first.strip():
                fg_params["firstname"] = in_first.strip()
            if in_mid.strip():
                fg_params["middlename"] = in_mid.strip()
            if in_last.strip():
                fg_params["lastname"] = in_last.strip()
            fg_url = "https://www.findagrave.com/memorial/search?" + urllib.parse.urlencode(fg_params)

            bg_params = {}
            given_str = " ".join(p.strip() for p in (in_first, in_mid) if p and p.strip())
            if given_str:
                bg_params["given_names"] = given_str
            if in_last.strip():
                bg_params["family_names"] = in_last.strip()
            bg_url = "https://billiongraves.com/search/results?" + urllib.parse.urlencode(bg_params)

            anc_url = "https://www.ancestry.com/search/"
            fs_url = "https://www.familysearch.org/en/search/"

            st.caption("📋 Copy-ready search text (for pasting into Ancestry or FamilySearch):")
            st.code(q_broad, language=None)

            gl_r1_c1, gl_r1_c2, gl_r1_c3 = st.columns(3)
            with gl_r1_c1:
                st.link_button("🔎 Google Genealogy", g_url, use_container_width=True)
            with gl_r1_c2:
                st.link_button("🪦 Find a Grave", fg_url, use_container_width=True)
            with gl_r1_c3:
                st.link_button("⚱️ BillionGraves", bg_url, use_container_width=True)

            gl_r2_c1, gl_r2_c2 = st.columns(2)
            with gl_r2_c1:
                st.link_button("🌲 Open Ancestry Search", anc_url, use_container_width=True)
            with gl_r2_c2:
                st.link_button("📜 Open FamilySearch", fs_url, use_container_width=True)
        else:
            st.caption("Enter at least a first name, last name, or clue above to activate the search buttons.")

        st.markdown("---")
        st.markdown("#### 🕰️ Era, Setting & Group Dynamics Clues (Cached On-Demand)")
        cache_obj = _load_clues_cache(app_dir)
        cached_entry = cache_obj.get(pf.lower())

        btn_c1, btn_c2 = st.columns([2, 1])
        with btn_c1:
            run_lbl = "🔄 Re-Analyze Era & Clues (AI)" if cached_entry else "🕰️ Estimate Era, Setting & Group Clues (AI)"
            if st.button(run_lbl, key=f"btn_detective_ai_{ukey}", use_container_width=True):
                with st.spinner("Examining photo clues and matching audio transcripts..."):
                    ok_ai, res_ai = run_photo_detective_ai(
                        group,
                        db=db,
                        doc_transcript_lookup=doc_transcript_lookup,
                        photo_ocr_lookup=photo_ocr_lookup,
                        sqlite_path=sqlite_path,
                        app_dir=app_dir,
                        format_mmss_fn=format_mmss_fn,
                        get_safe_display_image_fn=get_safe_display_image_fn,
                    )
                if ok_ai:
                    cached_entry = res_ai
                    st.rerun()
                else:
                    st.warning(res_ai)
        with btn_c2:
            if cached_entry and st.button("🗑️ Clear Cache", key=f"btn_detective_clr_{ukey}", use_container_width=True):
                cache_obj.pop(pf.lower(), None)
                _save_clues_cache(app_dir, cache_obj)
                st.rerun()

        if isinstance(cached_entry, dict) and cached_entry.get("analysis_markdown"):
            st.caption(f"Cached ({cached_entry.get('model', PHOTO_DETECTIVE_MODEL)}) · Updated {cached_entry.get('analyzed_at', '')}")
            st.markdown(cached_entry["analysis_markdown"])