import shutil
# =====================================================================
# VERSION: v9.12
# REMARK: Added 'Sync from Drive & Rebuild Museum' button calling
#   sync_and_rebuild_museum_v2.1.bat with live streaming, fixed pending
#   scan estimation so gallery fronts aren't counted as pending docs,
#   and made scan OCR inside 'Update Everything' opt-in only.
# =====================================================================
import os
import streamlit as st

def _has_secret(key: str) -> bool:
    try:
        return key in st.secrets
    except Exception:
        return False


# -------------------------------------------------------------
# ONLINE / READ-ONLY MODE CONFIGURATION
# -------------------------------------------------------------
# Stays False on your local PC workshop. Set env var MUSEUM_ONLINE_READONLY=1
# (or Streamlit secret ONLINE_READONLY = true) on the web host to hide admin tools.
def _detect_online_readonly():
    env_flag = os.environ.get("MUSEUM_ONLINE_READONLY", "").strip().lower()
    if env_flag in ("1", "true", "yes"):
        return True
    try:
        if str(st.secrets.get("ONLINE_READONLY", "")).strip().lower() in ("1", "true", "yes"):
            return True
    except Exception:
        pass
    return False

ONLINE_READONLY = _detect_online_readonly()
MUSEUM_FOLDER_ID = "1SvlgkvBHba5llIeJ8eLmbJOLbE40_Gp5"

def get_readonly_drive_service():
    """Return an authenticated Google Drive v3 client with strict read-only scope."""
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    scopes = ["https://www.googleapis.com/auth/drive.readonly"]
    # 1) Online host: read credentials dict from Streamlit secrets
    try:
        if _has_secret("gcp_service_account"):
            creds = service_account.Credentials.from_service_account_info(
                dict(st.secrets["gcp_service_account"]), scopes=scopes
            )
            return build("drive", "v3", credentials=creds, cache_discovery=False)
    except Exception:
        pass
    # 2) Local PC test: read isolated key file outside museum/Drive folders
    key_path = os.environ.get(
        "MUSEUM_DRIVE_KEY_PATH",
        r"C:\stump_museum_secrets\pearl-stump-museum-viewer-c02d516dbc03.json",
    )
    if os.path.isfile(key_path):
        creds = service_account.Credentials.from_service_account_file(key_path, scopes=scopes)
        return build("drive", "v3", credentials=creds, cache_discovery=False)
    return None

import streamlit.components.v1 as components
import json
import os
import re
import io
import sys
import html
import time
import base64
import hashlib
import sqlite3
import subprocess
import urllib.parse
from datetime import datetime
from pathlib import Path
from PIL import Image, ImageOps, ImageEnhance

Image.MAX_IMAGE_PIXELS = None
try:
    from PIL import ImageFile
    ImageFile.LOAD_TRUNCATED_IMAGES = True
except Exception:
    pass

st.set_page_config(page_title="Pearl Stump Museum - Master Archive Viewer v9.12", layout="wide", initial_sidebar_state="collapsed")
st.session_state["corr_expander_open"]=False
if not st.session_state.get("corr_expander_open"):
    components.html("<script>if(!window.parent._museumSbDone){window.parent._museumSbDone=1;try{window.parent.localStorage.setItem('stSidebarCollapsed','true');}catch(e){}var d=window.parent.document,n=0,tm=setInterval(function(){n++;var sb=d.querySelector('section[data-testid=stSidebar]');if(sb){if(sb.offsetWidth>120){var b=sb.querySelector('[data-testid=stSidebarCollapseButton] button,button');if(b)b.click();}clearInterval(tm);}if(n==20)clearInterval(tm);},150);}</script>",height=0)

st.markdown("""
<style>
[data-testid="stSidebar"] [data-testid="stAlert"] p,
[data-testid="stSidebar"] [data-testid="stAlert"] span,
[data-testid="stSidebar"] [data-testid="stAlert"] div {
    color: #111827 !important;
}
</style>
""", unsafe_allow_html=True)

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(APP_DIR, ".cache")
SEARCH_DB_PATH = os.path.join(APP_DIR, "search_index.db")
os.makedirs(CACHE_DIR, exist_ok=True)

DECADES = ["Birth – 1930s", "1940s", "1950s", "1960s", "1970s", "1980s & Later"]

# -------------------------------------------------------------
# AUTOMATIC VERSION BACKUP SYSTEM (v8.91)
# -------------------------------------------------------------
def auto_backup_current_version():
    try:
        backup_dir = os.path.join(APP_DIR, "backups")
        os.makedirs(backup_dir, exist_ok=True)
        current_script_path = os.path.abspath(__file__)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_filename = f"app_v8.91_{timestamp}.py"
        backup_path = os.path.join(backup_dir, backup_filename)

        if not os.path.exists(backup_path):
            with open(current_script_path, "r", encoding="utf-8") as src:
                content = src.read()
            with open(backup_path, "w", encoding="utf-8") as dst:
                dst.write(
                    content
                    + "\n# REMARK: v8.91 - Drive sync batch button + accurate pending counter + opt-in OCR in Update Everything."
                )
    except Exception:
        pass

auto_backup_current_version()

# Harmonized Theme Color Schemes
THEMES = {
    "Classic Museum (Light)": {
        "bg": "#ffffff", "text": "#31333F", "sidebar_bg": "#f8f9fa",
        "sidebar_text": "#31333F", "card_bg": "#f8f9fa", "border": "#e0e0e0"
    },
    "Archival Sepia": {
        "bg": "#fbf0d9", "text": "#4a3b32", "sidebar_bg": "#f4e4c1",
        "sidebar_text": "#4a3b32", "card_bg": "#ebd8b0", "border": "#d4b886"
    },
    "Midnight Dark": {
        "bg": "#0e1117", "text": "#fafafa", "sidebar_bg": "#161b22",
        "sidebar_text": "#fafafa", "card_bg": "#1f2937", "border": "#374151"
    },
    "Gilded Antique (Gold & Charcoal)": {
        "bg": "#1c1b18", "text": "#f3e5ab", "sidebar_bg": "#262420",
        "sidebar_text": "#f3e5ab", "card_bg": "#33302a", "border": "#c5a059"
    }
}

db_path = os.path.join(APP_DIR, "lucille_stump_museum_database_v2.json")
if not os.path.exists(db_path) and _has_secret("gcp_service_account"):
    try:
        import io
        from google.oauth2 import service_account
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaIoBaseDownload

        _creds = service_account.Credentials.from_service_account_info(
            dict(st.secrets["gcp_service_account"]),
            scopes=["https://www.googleapis.com/auth/drive.readonly"],
        )
        _drive = build("drive", "v3", credentials=_creds)
        _db_file_id = st.secrets.get("GDRIVE_DB_FILE_ID", "1WvIMDoLD3urbnrxRuN6fzmW9kKqrrZ7u")
        _req = _drive.files().get_media(fileId=_db_file_id)
        _buf = io.BytesIO()
        _dl = MediaIoBaseDownload(_buf, _req)
        _done = False
        while not _done:
            _, _done = _dl.next_chunk()
        with open(db_path, "wb") as _f:
            _f.write(_buf.getvalue())
    except Exception as _e:
        st.error(f"Could not download database from Google Drive: {_e}")
        st.stop()
if not os.path.exists(db_path):
    st.error(f"Database file not found: {db_path}")
    st.stop()

def format_mmss(seconds):
    total = max(0, int(float(seconds or 0)))
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs:d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"

def format_duration_estimate(total_seconds):
    total = max(0, int(round(total_seconds)))
    if total < 60:
        return f"~{max(5, total)} sec"
    mins = max(1, round(total / 60))
    if mins < 60:
        return f"~{mins} min"
    hrs, rem_m = divmod(mins, 60)
    return f"~{hrs} hr {rem_m} min" if rem_m else f"~{hrs} hr"

@st.cache_data(show_spinner=False)
def _import_drive_transcripts():
    drive_tx = Path.home() / "My Drive" / "Robey Stump Family Pictures" / "transcripts"
    local_tx = Path(APP_DIR) / "transcripts"
    local_tx.mkdir(parents=True, exist_ok=True)
    copied = []
    if drive_tx.is_dir():
        for jf in sorted(drive_tx.glob("*.json")):
            dst = local_tx / jf.name
            if not dst.exists() or jf.stat().st_mtime > dst.stat().st_mtime:
                shutil.copy2(jf, dst)
                copied.append(jf.name)
    return copied

def _get_drive_museum_root():
    for cand in (
        Path.home() / "My Drive" / "Robey Stump Family Pictures",
        Path(r"G:\My Drive\Robey Stump Family Pictures"),
        Path(r"I:\My Drive\Robey Stump Family Pictures"),
    ):
        if cand.is_dir():
            return cand
    return None


def _get_worker_queue_dirs():
    drive_root = _get_drive_museum_root()
    worker_defs = [
        ("Main Dell (queue_dell)", "queue_dell"),
        ("Second i7 / Worker 1 (queue_worker1)", "queue_worker1"),
        ("Dell i5 / Worker 2 (queue_worker2)", "queue_worker2"),
    ]
    found = []
    if drive_root is not None:
        mp3_base = drive_root / "MP3"
        mp3_base.mkdir(parents=True, exist_ok=True)
        for label, qname in worker_defs:
            qd = (mp3_base / qname).resolve()
            qd.mkdir(parents=True, exist_ok=True)
            found.append((label, qname, qd))
        return found
    for label, qname in worker_defs:
        qd = (Path(APP_DIR) / "MP3" / qname).resolve()
        qd.mkdir(parents=True, exist_ok=True)
        found.append((label, qname, qd))
    return found


def find_untranscribed_mp3s():
    # Compare unique MP3 filenames across local museum and Google Drive MP3 folders against existing transcripts.
    base = Path(APP_DIR)
    drive_root = _get_drive_museum_root()
    t_dirs = [d for d in (base / "transcripts", base / "Transcripts", base / "Tapes" / "Transcripts") if d.is_dir()]
    if drive_root is not None:
        for sub in ("transcripts", "Transcripts"):
            dtd = drive_root / sub
            if dtd.is_dir():
                t_dirs.append(dtd)

    tr_stems = set()
    tr_nums = set()
    for d in t_dirs:
        for p in d.iterdir():
            if p.is_file() and p.suffix.lower() in (".json", ".txt", ".srt", ".vtt"):
                stem_l = p.stem.lower()
                if stem_l.startswith("status_"):
                    continue
                tr_stems.add(stem_l)
                m = re.search(r"(\d+)", stem_l)
                if m:
                    tr_nums.add(int(m.group(1)))

    skip_dirs = {
        ".cache", "backups", ".git", "__pycache__", ".venv", "venv",
        "faster-whisper-xxl", "excluded_audio", "labels", "removed_from_museum",
    }
    scan_roots = [base]
    if drive_root is not None:
        for sub in ("MP3", "Grandma Stump tapes"):
            cand = drive_root / sub
            if cand.is_dir():
                scan_roots.append(cand)

    unique_mp3_by_name = {}
    for sroot in scan_roots:
        for root, dirs, files in os.walk(sroot):
            dirs[:] = [d for d in dirs if d.lower() not in skip_dirs and not d.startswith(".")]
            for fname in sorted(files):
                fn_l = fname.lower()
                if fn_l.endswith(".mp3") and fn_l != "1981-001.mp3":
                    full_p = os.path.abspath(os.path.join(root, fname))
                    if fn_l not in unique_mp3_by_name:
                        unique_mp3_by_name[fn_l] = full_p

    mp3s = [unique_mp3_by_name[k] for k in sorted(unique_mp3_by_name.keys())]
    missing = []
    for p in mp3s:
        bname = os.path.basename(p)
        stem_l = os.path.splitext(bname)[0].lower()
        m = re.search(r"(\d+)", stem_l)
        t_num = int(m.group(1)) if m else None
        if stem_l not in tr_stems and (t_num is None or t_num not in tr_nums):
            try:
                rel_p = os.path.relpath(p, base)
            except ValueError:
                rel_p = bname
            missing.append({"file_name": bname, "rel_path": rel_p, "full_path": p, "tape_num": t_num})
    return len(mp3s), missing


def read_worker_status_map():
    # Read status_<tape_id>.json files from local and Drive transcripts folders
    status_by_stem = {}
    drive_root = _get_drive_museum_root()
    tx_dirs = [Path(APP_DIR) / "transcripts"]
    if drive_root is not None:
        tx_dirs.append(drive_root / "transcripts")
    for td in tx_dirs:
        if not td.is_dir():
            continue
        for sf in sorted(td.glob("status_*.json")):
            try:
                data = json.loads(sf.read_text(encoding="utf-8"))
                tid = str(data.get("tape_id") or sf.stem.replace("status_", "", 1)).strip().lower()
                if not tid:
                    continue
                prev = status_by_stem.get(tid)
                if not prev or str(data.get("updated_at", "")) >= str(prev.get("updated_at", "")):
                    status_by_stem[tid] = data
            except Exception:
                pass
    return status_by_stem


def list_tape_queue_items():
    # Return active MP3s in worker queue folders (auto-moving finished ones back to MP3) + unassigned MP3s
    _, missing_list = find_untranscribed_mp3s()
    drive_root = _get_drive_museum_root()
    tx_dirs = [Path(APP_DIR) / "transcripts"]
    if drive_root is not None:
        tx_dirs.append(drive_root / "transcripts")
    done_stems = set()
    for td in tx_dirs:
        if td.is_dir():
            for jf in td.glob("*.json"):
                if not jf.name.lower().startswith("status_") and jf.stat().st_size > 100:
                    done_stems.add(jf.stem.lower())

    status_map = read_worker_status_map()
    queued_items = []
    for w_label, qname, qdir in _get_worker_queue_dirs():
        if not qdir.is_dir():
            continue
        for mp in sorted(qdir.glob("*.mp3")):
            stem_l = mp.stem.lower()
            if stem_l in done_stems:
                # Auto-clean completed tape out of worker queue folder
                try:
                    archive_dir = (drive_root / "MP3") if (drive_root and (drive_root / "MP3").is_dir()) else qdir.parent
                    dest = archive_dir / mp.name
                    if dest.exists():
                        mp.unlink()
                    else:
                        shutil.move(str(mp), str(dest))
                except Exception:
                    pass
                continue
            st_info = status_map.get(stem_l, {})
            state = st_info.get("state", "queued")
            worker = st_info.get("worker", qname)
            seg_done = st_info.get("segments_done")
            last_ts = st_info.get("last_timestamp")
            badge = state.upper()
            if state == "in_progress" and seg_done is not None:
                badge = f"IN PROGRESS ({seg_done} segs, at {last_ts or '00:00'})"
            elif state == "started":
                badge = f"STARTED on {worker}"
            queued_items.append({
                "file_name": mp.name,
                "queue_label": f"{w_label} — {badge}",
                "queue_name": qname,
                "path": mp,
                "status_info": st_info,
            })
    return queued_items, missing_list


def move_mp3_to_queue(mp3_path_str, target_choice):
    # Move an MP3 into a selected worker queue folder or back to the main MP3/TAPES folder.
    src_p = Path(mp3_path_str)
    if not src_p.is_file():
        return False, f"File not found: {src_p.name}"
    if target_choice == "Return to Main MP3 Folder":
        drive_root = _get_drive_museum_root()
        dest_dir = (drive_root / "MP3") if (drive_root and (drive_root / "MP3").is_dir()) else (Path(APP_DIR) / "TAPES")
    else:
        q_map = {qlabel: qdir for qlabel, _, qdir in _get_worker_queue_dirs()}
        dest_dir = q_map.get(target_choice)
        if not dest_dir:
            return False, f"Unknown queue target: {target_choice}"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_p = dest_dir / src_p.name
    if src_p.resolve() == dest_p.resolve():
        return True, f"{src_p.name} is already in {target_choice}."
    shutil.move(str(src_p), str(dest_p))
    return True, f"Moved {src_p.name} -> {dest_dir}"


@st.cache_data(show_spinner=False)
def estimate_pending_workflow():
    # Count remaining un-processed photo backs, actual document/letter scans, new Drive/local photos, and tapes.
    base = Path(APP_DIR)
    photos_dir = base / "Photos"
    if not photos_dir.is_dir():
        photos_dir = base / "photos"

    valid_exts = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
    skip_dirs = {
        ".cache", "__pycache__", "transcripts", "document_transcripts",
        "tape_verification_cache", "tape_summaries", "backups", ".git",
        "faster-whisper-xxl", ".venv", "venv", "tapes", "labels",
        "app.py versions", "other app files", "removed_from_museum",
    }
    back_re = re.compile(r"\d+[a-zA-Z]+$")

    backs_json = base / "photo_backs_transcripts.json"
    done_backs = set()
    if backs_json.is_file():
        try:
            bdata = json.loads(backs_json.read_text(encoding="utf-8"))
            if isinstance(bdata, dict):
                for k, v in bdata.items():
                    if isinstance(v, dict) and v.get("status") == "ok":
                        done_backs.add(k.replace("\\", "/").lower())
        except Exception:
            pass

    docs_dir = base / "document_transcripts"
    existing_doc_files = set()
    if docs_dir.is_dir():
        for jf in docs_dir.glob("*.json"):
            try:
                rec = json.loads(jf.read_text(encoding="utf-8"))
                if not isinstance(rec, dict):
                    continue
                fn = str(rec.get("file_name") or "").strip().lower()
                if fn:
                    existing_doc_files.add(fn)
            except Exception:
                pass

    known_catalog_files = set()
    if os.path.isfile(db_path):
        try:
            _db_tmp = json.loads(Path(db_path).read_text(encoding="utf-8"))
            for _pr in _db_tmp.get("photo_catalog") or []:
                if isinstance(_pr, dict) and _pr.get("file_name"):
                    known_catalog_files.add(str(_pr["file_name"]).strip().lower())
        except Exception:
            pass

    rem_backs = 0
    rem_docs = 0
    rem_photos_new = 0
    drive_new_docs = 0
    drive_new_photos = 0

    if photos_dir.is_dir():
        for root, dirs, files in os.walk(photos_dir):
            dirs[:] = [d for d in dirs if d.lower() not in skip_dirs and not d.startswith(".")]
            rel_folder = os.path.relpath(root, photos_dir)
            for fname in files:
                p = Path(root) / fname
                if p.suffix.lower() not in valid_exts:
                    continue
                abs_p = p.resolve()
                try:
                    rel_posix = str(abs_p.relative_to(base.resolve())).replace("\\", "/")
                except Exception:
                    rel_posix = fname

                is_back = (not p.stem.lower().startswith("adoc")) and bool(back_re.search(p.stem))
                if is_back:
                    if rel_posix.lower() not in done_backs and fname.lower() not in done_backs:
                        rem_backs += 1

                is_doc_candidate = (
                    p.stem.lower().startswith("adoc")
                    or "letter" in rel_folder.lower()
                    or "doc" in rel_folder.lower()
                    or ("letters or documents" in rel_folder.lower())
                )
                if is_doc_candidate and fname.lower() not in existing_doc_files:
                    rem_docs += 1
                elif not is_back and fname.lower() not in known_catalog_files:
                    rem_photos_new += 1

    drive_root = _get_drive_museum_root()
    if drive_root is not None:
        for d_sub in ("Letters or Documents", "Photos", "photos"):
            d_path = drive_root / d_sub
            if not d_path.is_dir():
                continue
            for root, dirs, files in os.walk(d_path):
                dirs[:] = [d for d in dirs if d.lower() not in skip_dirs and not d.startswith(".")]
                rel_f = os.path.relpath(root, d_path)
                for fname in files:
                    ext = Path(fname).suffix.lower()
                    if ext not in valid_exts and ext != ".pdf":
                        continue
                    is_doc_d = (
                        ext == ".pdf"
                        or Path(fname).stem.lower().startswith("adoc")
                        or "letter" in d_sub.lower()
                        or "doc" in d_sub.lower()
                        or "letter" in rel_f.lower()
                        or "doc" in rel_f.lower()
                    )
                    if is_doc_d and fname.lower() not in existing_doc_files:
                        if not (base / "Photos" / "Letters or Documents" / fname).is_file():
                            drive_new_docs += 1
                    elif fname.lower() not in known_catalog_files:
                        if not (base / "Photos" / fname).is_file():
                            drive_new_photos += 1

    rem_tapes = 0
    existing_hashes = {}
    if os.path.isfile(db_path):
        try:
            d_obj = json.loads(Path(db_path).read_text(encoding="utf-8"))
            for t in d_obj.get("tape_catalog") or []:
                m = re.search(r"(\d{1,3})", str(t.get("source_id") or ""))
                if m and t.get("summary") and t.get("summary_hash"):
                    existing_hashes[f"{int(m.group(1)):03d}"] = t["summary_hash"]
        except Exception:
            pass

    for t_cand in (base / "Tapes" / "Transcripts", base / "Transcripts", base / "transcripts"):
        if t_cand.is_dir():
            for jf in t_cand.glob("Stump*.json"):
                m = re.search(r"(\d{1,3})", jf.stem)
                if not m:
                    continue
                t_num = f"{int(m.group(1)):03d}"
                if t_num not in existing_hashes:
                    rem_tapes += 1
            break

    low_sec = 6 + (rem_backs * 3.0) + (rem_docs * 2.2) + (rem_photos_new * 0.4) + (rem_tapes * 2.5)
    high_sec = 10 + (rem_backs * 5.0) + (rem_docs * 3.8) + (rem_photos_new * 1.0) + (rem_tapes * 4.0)
    return {
        "rem_backs": rem_backs,
        "rem_docs": rem_docs,
        "rem_photos_new": rem_photos_new,
        "drive_new_docs": drive_new_docs,
        "drive_new_photos": drive_new_photos,
        "rem_tapes": rem_tapes,
        "low_sec": low_sec,
        "high_sec": high_sec,
    }


@st.cache_data(show_spinner=False)
def load_raw_whisper_segments_by_tape():
    """Load cleaned timestamped Whisper segments per tape number from transcripts/*.json."""
    transcripts_dir = os.path.join(APP_DIR, "transcripts")
    if not os.path.isdir(transcripts_dir):
        return {}

    raw_by_tape = {}
    for fname in sorted(os.listdir(transcripts_dir)):
        if not fname.lower().endswith(".json"):
            continue
        m = re.search(r'stump\s*0*(\d+)', fname, re.IGNORECASE)
        if not m:
            continue
        t_num = int(m.group(1))
        if t_num <= 0:
            continue
        fpath = os.path.join(transcripts_dir, fname)
        try:
            with open(fpath, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            continue

        segs = data.get("segments") if isinstance(data, dict) else None
        if not segs:
            continue

        cleaned_segs = []
        for s in segs:
            txt = re.sub(r'\s+', ' ', str(s.get("text") or "")).strip()
            if not txt:
                continue
            cleaned_segs.append({
                "start": float(s.get("start") or 0.0),
                "end": float(s.get("end") or 0.0),
                "text": txt,
            })
        if cleaned_segs:
            raw_by_tape.setdefault(t_num, []).extend(cleaned_segs)
    return raw_by_tape


def render_full_tape_transcript_expander(t_num, key_prefix="tx", hl_terms=None):
    """Render a collapsed expander with the complete timestamped Whisper transcript and optional search highlights."""
    segs = load_raw_whisper_segments_by_tape().get(t_num, [])
    if not segs:
        return
    clean_terms = list(dict.fromkeys(
        t.strip() for t in (hl_terms or []) if isinstance(t, str) and len(t.strip()) >= 2
    ))
    rx = (
        re.compile(r"\b(?:" + "|".join(re.escape(t) for t in clean_terms) + r")\w*\b", re.I)
        if clean_terms
        else None
    )
    lines = []
    match_total = 0
    for s in segs:
        ts = format_mmss(s.get("start", 0.0))
        txt = html.escape(str(s.get("text") or "").strip())
        if not txt:
            continue
        if rx:
            hits = len(rx.findall(txt))
            if hits:
                match_total += hits
                txt = rx.sub(
                    lambda m: (
                        "<mark style='background:#facc15; color:#111827; "
                        "padding:0 3px; border-radius:3px; font-weight:700;'>"
                        + m.group(0)
                        + "</mark>"
                    ),
                    txt,
                )
        lines.append(f"<b>[{ts}]</b> {txt}")
    lbl = "📜 Read Full Transcript"
    if match_total > 0:
        lbl = f"📜 Read Full Transcript ({match_total} match{'es' if match_total != 1 else ''})"
    with st.expander(lbl, expanded=False):
        body_html = "<br>".join(lines)
        st.markdown(
            f"<div class='museum-transcript-box' style='max-height:420px; overflow-y:auto;'>{body_html}</div>",
            unsafe_allow_html=True,
        )

FAMILY_AND_PLACE_TERMS = [
    "Frances", "Dee", "Desiree", "Troy", "Pam", "Jarom", "Vance", "Kristin", "Kara",
    "Allan", "Edress", "Ruth", "Tiffany", "Sharlyn", "Leslie", "James", "Doris", "Bob",
    "Jan", "Marian", "Aaron", "Bill", "Billy", "Martha", "Clarence", "Kathleen",
    "Betty", "Carl", "Ernest", "Grace", "Mora", "Arva", "Arlone", "Lee", "Helen",
    "Shirley", "Frank", "Robey", "Stump", "Twitchell", "Wheeler", "Kenny",
    "Morgantown", "Fairmont", "Las Vegas", "Helena", "Nampa", "Barstow", "Columbus", "Bishop"
]
SPELLING_RULES_PATH = os.path.join(APP_DIR, "family_spelling_rules.json")


def load_spelling_rules() -> dict:
    if os.path.isfile(SPELLING_RULES_PATH):
        try:
            with open(SPELLING_RULES_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return {str(k).strip(): str(v).strip() for k, v in data.items() if str(k).strip() and str(v).strip()}
        except Exception:
            pass
    return {}


def save_spelling_rule(wrong_word: str, right_word: str) -> dict:
    rules = load_spelling_rules()
    w = (wrong_word or "").strip()
    r = (right_word or "").strip()
    if w and r:
        rules[w] = r
        with open(SPELLING_RULES_PATH, "w", encoding="utf-8") as f:
            json.dump(rules, f, indent=2, ensure_ascii=False)
    return rules


UNDO_SNAPSHOTS_DIR = os.path.join(APP_DIR, "backups", "undo_snapshots")
os.makedirs(UNDO_SNAPSHOTS_DIR, exist_ok=True)


def _create_correction_snapshot(snap_id: str, file_paths: list) -> dict:
    """Copy exact pre-change files into backups/undo_snapshots/<snap_id>/ so any correction can be undone in 1 click."""
    sdir = os.path.join(UNDO_SNAPSHOTS_DIR, snap_id)
    os.makedirs(sdir, exist_ok=True)
    manifest_files = []
    seen = set()
    for idx, fp in enumerate(file_paths):
        if not fp or not os.path.isfile(fp):
            continue
        abs_p = os.path.abspath(fp)
        norm_p = os.path.normcase(abs_p)
        if norm_p in seen:
            continue
        seen.add(norm_p)
        bname = f"{idx:04d}_{os.path.basename(abs_p)}"
        shutil.copy2(abs_p, os.path.join(sdir, bname))
        manifest_files.append({"snap_name": bname, "original_path": abs_p})
    manifest = {
        "snap_id": snap_id,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "files": manifest_files,
    }
    with open(os.path.join(sdir, "snapshot_manifest.json"), "w", encoding="utf-8") as mf:
        json.dump(manifest, mf, indent=2, ensure_ascii=False)
    return manifest


def undo_correction_entry(entry: dict):
    """Restore pre-change files from snapshot (or reverse global rule) and return pre-fill info to resend cleanly."""
    if not isinstance(entry, dict):
        return False, "No correction selected to undo."
    snap_id = str(entry.get("snapshot_id") or "").strip()
    restored = 0

    rep_txt = str(entry.get("replacement_text") or "")
    wrong_w, right_w = _split_find_replace_pair(rep_txt)
    if (entry.get("action") == "Global Spelling Rule" or entry.get("target") == "ALL_MUSEUM_ITEMS") and wrong_w:
        if os.path.isfile(SPELLING_RULES_PATH):
            try:
                rules = load_spelling_rules()
                del_keys = [k for k in rules if k.lower() == wrong_w.lower()]
                for k in del_keys:
                    del rules[k]
                with open(SPELLING_RULES_PATH, "w", encoding="utf-8") as f:
                    json.dump(rules, f, indent=2, ensure_ascii=False)
            except Exception:
                pass

    sdir = os.path.join(UNDO_SNAPSHOTS_DIR, snap_id) if snap_id else ""
    mpath = os.path.join(sdir, "snapshot_manifest.json") if sdir else ""
    if mpath and os.path.isfile(mpath):
        try:
            with open(mpath, "r", encoding="utf-8") as mf:
                manifest = json.load(mf)
            for item in manifest.get("files") or []:
                sp = os.path.join(sdir, item.get("snap_name", ""))
                op = item.get("original_path", "")
                if os.path.isfile(sp) and op:
                    os.makedirs(os.path.dirname(op), exist_ok=True)
                    shutil.copy2(sp, op)
                    restored += 1
        except Exception as exc:
            return False, f"Snapshot restore error: {exc}"
    elif wrong_w and right_w and wrong_w.lower() != right_w.lower():
        pat_rev = re.compile(r"\b" + re.escape(right_w) + r"\b", re.IGNORECASE)
        for sub_name, fields in (
            ("document_transcripts", ("text", "transcript", "ocr_text")),
            ("tape_summaries", ("title", "summary_details", "summary", "key_conversational_details", "overall_summary", "formatted_details")),
        ):
            sub_d = os.path.join(APP_DIR, sub_name)
            if not os.path.isdir(sub_d):
                continue
            for fn in os.listdir(sub_d):
                if not fn.lower().endswith(".json"):
                    continue
                fp = os.path.join(sub_d, fn)
                try:
                    with open(fp, "r", encoding="utf-8") as f:
                        obj = json.load(f)
                except Exception:
                    continue
                chg = False
                if isinstance(obj, dict):
                    for fld in fields:
                        if isinstance(obj.get(fld), str):
                            nv = pat_rev.sub(wrong_w, obj[fld])
                            if nv != obj[fld]:
                                obj[fld] = nv
                                chg = True
                if chg:
                    with open(fp, "w", encoding="utf-8") as f:
                        json.dump(obj, f, indent=2, ensure_ascii=False)
                    restored += 1
        if os.path.isfile(db_path):
            with open(db_path, "r", encoding="utf-8") as f:
                db_obj = json.load(f)
            chg = False
            for prec in db_obj.get("photo_catalog") or []:
                if isinstance(prec, dict):
                    for fld in ("back_notes", "ocr_text", "notes","caption","description","title"):
                        if isinstance(prec.get(fld), str):
                            nv = pat_rev.sub(wrong_w, prec[fld])
                            if nv != prec[fld]:
                                prec[fld] = nv
                                chg = True
            for trec in db_obj.get("tape_catalog") or []:
                if isinstance(trec, dict):
                    for fld in ("title", "summary_details", "summary", "key_conversational_details"):
                        if isinstance(trec.get(fld), str):
                            nv = pat_rev.sub(wrong_w, trec[fld])
                            if nv != trec[fld]:
                                trec[fld] = nv
                                chg = True
            if chg:
                with open(db_path, "w", encoding="utf-8") as f:
                    json.dump(db_obj, f, indent=2, ensure_ascii=False)
                restored += 1

    qa_cache = os.path.join(APP_DIR, "archivist_qa_cache.json")
    if os.path.isfile(qa_cache):
        try:
            os.remove(qa_cache)
        except Exception:
            pass

    return True, f"Undid correction and restored {restored} file(s)."


def apply_global_spelling_fix(wrong_word: str, right_word: str, save_rule: bool = True, snap_id: str = None):
    w = (wrong_word or "").strip()
    r = (right_word or "").strip()
    if not w or not r:
        return False, "Enter both the incorrect word/name and the correct spelling."
    if save_rule:
        save_spelling_rule(w, r)

    pat = re.compile(r"\b" + re.escape(w) + r"\b", re.IGNORECASE)
    backup_dir = os.path.join(APP_DIR, "backups")
    os.makedirs(backup_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if snap_id:
        _pre_files = [SPELLING_RULES_PATH, os.path.join(APP_DIR, "lucille_stump_museum_database_v2.json")]
        for _sd in ("tape_summaries", "transcripts", "document_transcripts"):
            _sdp = os.path.join(APP_DIR, _sd)
            if os.path.isdir(_sdp):
                for _fn in os.listdir(_sdp):
                    if _fn.lower().endswith((".json", ".txt")):
                        _pre_files.append(os.path.join(_sdp, _fn))
        _create_correction_snapshot(snap_id, _pre_files)
    touched = 0

    def sub_clean(val: str) -> str:
        out = pat.sub(r, val)
        out = re.sub(r"\b([A-Za-z][A-Za-z'\-\. ]{1,30})\s*\(\s*\1\s*\)", r"\1", out, flags=re.IGNORECASE)
        return re.sub(r"\s{2,}", " ", out).strip()

    # A. Master database JSON (tapes + photos)
    db_path = os.path.join(APP_DIR, "lucille_stump_museum_database_v2.json")
    if os.path.isfile(db_path):
        with open(db_path, "r", encoding="utf-8") as f:
            db_obj = json.load(f)
        db_changed = False
        for item in db_obj.get("tape_catalog") or []:
            if not isinstance(item, dict):
                continue
            for k in ("title", "summary_details", "summary", "key_conversational_details"):
                if isinstance(item.get(k), str):
                    nv = sub_clean(item[k])
                    if nv != item[k]:
                        item[k] = nv
                        db_changed = True
            for pk in ("people_mentioned", "people"):
                if isinstance(item.get(pk), list):
                    new_list = []
                    for nm in item[pk]:
                        nn = sub_clean(str(nm))
                        if nn not in new_list:
                            new_list.append(nn)
                    if new_list != item[pk]:
                        item[pk] = new_list
                        db_changed = True
        for p_rec in db_obj.get("photo_catalog") or []:
            if not isinstance(p_rec, dict):
                continue
            for fld in ("back_notes", "ocr_text", "notes"):
                if isinstance(p_rec.get(fld), str) and p_rec[fld].strip():
                    nv = sub_clean(p_rec[fld])
                    if nv != p_rec[fld]:
                        p_rec[fld] = nv
                        db_changed = True
        if db_changed:
            with open(os.path.join(backup_dir, f"lucille_stump_museum_database_v2_{stamp}.json"), "w", encoding="utf-8") as bf:
                json.dump(db_obj, bf, indent=2, ensure_ascii=False)
            with open(db_path, "w", encoding="utf-8") as f:
                json.dump(db_obj, f, indent=2, ensure_ascii=False)
            touched += 1

    # B. Individual tape_summaries/*.json
    ts_dir = os.path.join(APP_DIR, "tape_summaries")
    if os.path.isdir(ts_dir):
        for fn in os.listdir(ts_dir):
            if not fn.lower().endswith(".json"):
                continue
            fpath = os.path.join(ts_dir, fn)
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    obj = json.load(f)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            changed = False
            for k in ("title", "summary_details", "summary", "key_conversational_details"):
                if isinstance(obj.get(k), str):
                    nv = sub_clean(obj[k])
                    if nv != obj[k]:
                        obj[k] = nv
                        changed = True
            for pk in ("people_mentioned", "people"):
                if isinstance(obj.get(pk), list):
                    new_list = []
                    for nm in obj[pk]:
                        nn = sub_clean(str(nm))
                        if nn not in new_list:
                            new_list.append(nn)
                    if new_list != obj[pk]:
                        obj[pk] = new_list
                        changed = True
            if changed:
                with open(fpath, "w", encoding="utf-8") as f:
                    json.dump(obj, f, indent=2, ensure_ascii=False)
                touched += 1

    # C. Raw transcripts (Stump###.json / .txt)
    t_dir = os.path.join(APP_DIR, "transcripts")
    if os.path.isdir(t_dir):
        for fn in os.listdir(t_dir):
            fpath = os.path.join(t_dir, fn)
            if fn.lower().endswith(".json"):
                try:
                    with open(fpath, "r", encoding="utf-8") as f:
                        robj = json.load(f)
                except Exception:
                    continue
                if not isinstance(robj, dict):
                    continue
                changed = False
                if isinstance(robj.get("text"), str):
                    nt = sub_clean(robj["text"])
                    if nt != robj["text"]:
                        robj["text"] = nt
                        changed = True
                for seg in robj.get("segments") or []:
                    if isinstance(seg, dict) and isinstance(seg.get("text"), str):
                        nst = sub_clean(seg["text"])
                        if nst != seg["text"]:
                            seg["text"] = nst
                            changed = True
                if changed:
                    with open(fpath, "w", encoding="utf-8") as f:
                        json.dump(robj, f, indent=2, ensure_ascii=False)
                    touched += 1
            elif fn.lower().endswith(".txt"):
                try:
                    with open(fpath, "r", encoding="utf-8") as f:
                        rtxt = f.read()
                except Exception:
                    continue
                ntxt = sub_clean(rtxt)
                if ntxt != rtxt:
                    with open(fpath, "w", encoding="utf-8") as f:
                        f.write(ntxt)
                    touched += 1

    # D. document_transcripts/*.json (supports dict or list JSON records safely)
    d_dir = os.path.join(APP_DIR, "document_transcripts")
    if os.path.isdir(d_dir):
        for fn in os.listdir(d_dir):
            if not fn.lower().endswith(".json"):
                continue
            fpath = os.path.join(d_dir, fn)
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    dobj = json.load(f)
            except Exception:
                continue
            d_changed = False
            if isinstance(dobj, dict):
                for fld in ("text", "transcript", "ocr_text"):
                    if isinstance(dobj.get(fld), str):
                        nt = sub_clean(dobj[fld])
                        if nt != dobj[fld]:
                            dobj[fld] = nt
                            d_changed = True
            elif isinstance(dobj, list):
                for entry in dobj:
                    if isinstance(entry, dict):
                        for fld in ("text", "transcript", "ocr_text"):
                            if isinstance(entry.get(fld), str):
                                nt = sub_clean(entry[fld])
                                if nt != entry[fld]:
                                    entry[fld] = nt
                                    d_changed = True
            if d_changed:
                with open(fpath, "w", encoding="utf-8") as f:
                    json.dump(dobj, f, indent=2, ensure_ascii=False)
                touched += 1

    pb_p=os.path.join(APP_DIR,"photo_backs_transcripts.json")
    if os.path.isfile(pb_p): d=json.load(open(pb_p,encoding="utf-8")); isinstance(d,dict) and _patch_pb_dict(d,ref_low,ref_stem_low,action_mode,replacement_text) and (json.dump(d,open(pb_p,"w",encoding="utf-8"),indent=2,ensure_ascii=False),updated_files.append("photo_backs_transcripts.json"))
    return True, f"Updated '{w}' → '{r}' across {touched} file(s) and saved rule to family_spelling_rules.json."


_SAVED_SPELLING_RULES = load_spelling_rules()
for _canon_term in _SAVED_SPELLING_RULES.values():
    if _canon_term and _canon_term.lower() not in {x.lower() for x in FAMILY_AND_PLACE_TERMS}:
        FAMILY_AND_PLACE_TERMS.append(_canon_term)

NAME_PATTERNS = [(nm, re.compile(rf'\b{re.escape(nm)}\b', re.IGNORECASE)) for nm in FAMILY_AND_PLACE_TERMS]

def build_query_matched_timestamp_block(all_segs, raw_query, max_refs=12):
    """Find [MM:SS] timestamps and spoken lines in a tape's Whisper segments matching the active search query."""
    q = (raw_query or "").strip()
    if not all_segs or not q:
        return ""

    terms = []
    for m in re.finditer(r'"([^"]+)"|([^\s]+)', q):
        phrase = (m.group(1) or "").strip()
        word = (m.group(2) or "").strip()
        if phrase:
            cleaned = " ".join(re.findall(r"[A-Za-z0-9]+", phrase))
            if cleaned:
                terms.append(cleaned)
        elif word:
            for part in re.findall(r"[A-Za-z0-9]+", word):
                if len(part) >= 2:
                    terms.append(part)
    if not terms:
        return ""

    patterns = [re.compile(rf'\b{re.escape(t)}\w*\b', re.IGNORECASE) for t in terms]
    matched = []
    used_buckets = set()

    for seg in all_segs:
        txt = seg.get("text") or ""
        if any(p.search(txt) for p in patterns):
            bucket = int(seg["start"] // 35)
            if bucket not in used_buckets:
                used_buckets.add(bucket)
                matched.append((seg["start"], txt))
            if len(matched) >= max_refs:
                break

    if not matched:
        return ""

    lines = [f"**🎯 Where “{q}” Appears on This Tape (scrub audio slider to locate):**"]
    for start_s, raw_txt in matched:
        excerpt = raw_txt
        if len(excerpt) > 165:
            excerpt = excerpt[:162].rsplit(" ", 1)[0] + "…"
        lines.append(f"• **[{format_mmss(start_s)}]** “{excerpt}”")
    return "\n".join(lines)

def build_timestamp_reference_block(all_segs, summary_text="", max_refs=6):
    """Build clean [MM:SS] reference lines from Whisper segments so the user can scrub the audio slider directly."""
    if not all_segs:
        return ""
    if re.search(r'(?:\[\d{1,2}:\d{2}(?::\d{2})?\]|\b\d{1,2}:\d{2}:\d{2}\b)', summary_text or ""):
        return ""

    summary_low = (summary_text or "").lower()
    priority_terms = [nm for nm, _ in NAME_PATTERNS if re.search(rf'\b{re.escape(nm.lower())}\b', summary_low)]

    picked = []
    used_buckets = set()

    for nm in priority_terms:
        pat = re.compile(rf'\b{re.escape(nm)}\b', re.IGNORECASE)
        for seg in all_segs:
            if len(seg["text"].split()) < 6:
                continue
            if pat.search(seg["text"]):
                bucket = int(seg["start"] // 90)
                if bucket not in used_buckets:
                    used_buckets.add(bucket)
                    picked.append((seg["start"], nm, seg["text"]))
                    break
        if len(picked) >= max_refs:
            break

    if len(picked) < min(4, max_refs):
        substantive = [
            s for s in all_segs
            if len(s["text"].split()) >= 8 and not re.match(r'^(okay|yeah|uh-huh|hello|bye|all right)[\.\,\?\!\s]*$', s["text"], re.IGNORECASE)
        ]
        pool = substantive if len(substantive) >= 3 else all_segs
        needed = min(max_refs, len(pool)) - len(picked)
        if needed > 0:
            step = len(pool) / float(needed + 1)
            for i in range(1, needed + 1):
                seg = pool[min(len(pool) - 1, int(round(i * step)))]
                bucket = int(seg["start"] // 90)
                if bucket not in used_buckets:
                    used_buckets.add(bucket)
                    picked.append((seg["start"], "", seg["text"]))

    if not picked:
        return ""

    picked.sort(key=lambda x: x[0])
    lines = ["\n**⏱️ Timestamp Reference Guide (scrub audio slider to locate):**"]
    for start_s, topic_lbl, raw_txt in picked[:max_refs]:
        excerpt = raw_txt
        if len(excerpt) > 135:
            excerpt = excerpt[:132].rsplit(" ", 1)[0] + "…"
        prefix = f"*{topic_lbl}* — " if topic_lbl else ""
        lines.append(f"• **[{format_mmss(start_s)}]** {prefix}“{excerpt}”")
    return "\n".join(lines)

@st.cache_data(show_spinner=False)
def load_whisper_transcript_summaries():
    """Build automatic summaries, key topics, and timestamped highlights from transcripts/*.json for tapes lacking a written summary."""
    raw_by_tape = load_raw_whisper_segments_by_tape()
    summaries = {}
    for t_num, all_segs in raw_by_tape.items():
        if not all_segs:
            continue

        full_text = " ".join(s["text"] for s in all_segs)
        duration_sec = max((s["end"] for s in all_segs), default=0.0)
        word_count = len(full_text.split())

        mentioned = []
        for nm, pat in NAME_PATTERNS:
            if pat.search(full_text) and nm not in mentioned:
                mentioned.append(nm)

        substantive = [
            s for s in all_segs
            if len(s["text"].split()) >= 8 and not re.match(r'^(okay|yeah|uh-huh|hello|bye|all right)[\.\,\?\!\s]*$', s["text"], re.IGNORECASE)
        ]
        pool = substantive if len(substantive) >= 3 else all_segs
        sample_count = min(5, len(pool))
        if sample_count == 1:
            chosen = [pool[0]]
        else:
            step = (len(pool) - 1) / float(sample_count - 1)
            chosen = [pool[int(round(i * step))] for i in range(sample_count)]

        lead_clean = re.sub(r'^(hello|hi|okay|well|yeah|so)[\,\!\.\s]+', '', chosen[0]["text"], flags=re.IGNORECASE).strip()
        if len(lead_clean) > 78:
            lead_clean = lead_clean[:75].rsplit(" ", 1)[0] + "…"
        if mentioned:
            top_names = ", ".join(mentioned[:4])
            auto_title = f"Tape {t_num:03d} — {top_names}: “{lead_clean}”"
        else:
            auto_title = f"Tape {t_num:03d} — “{lead_clean}”"

        lines = [
            f"🎙️ **Auto-Generated Transcript Overview** (~{format_mmss(duration_sec)} audio · {word_count:,} transcribed words)"
        ]
        if mentioned:
            lines.append(f"**People & Places Mentioned:** {', '.join(mentioned[:14])}")
        lines.append("\n**Key Spoken Highlights & Timestamps:**")
        for seg in chosen:
            excerpt = seg["text"]
            if len(excerpt) > 210:
                excerpt = excerpt[:207].rsplit(" ", 1)[0] + "…"
            lines.append(f"• **[{format_mmss(seg['start'])}]** “{excerpt}”")

        summaries[t_num] = {
            "auto_title": auto_title,
            "auto_people": ", ".join(mentioned[:10]) if mentioned else "Lucille Pearl Robey Stump ('Pearl')",
            "auto_details": "\n".join(lines),
            "word_count": word_count,
            "duration_sec": duration_sec,
        }
    return summaries

def is_placeholder_tape_text(text):
    t = (text or "").strip().lower()
    if not t:
        return True
    placeholder_markers = (
        "pending transcript update",
        "detailed audio dictation and correspondence for tape",
        "will be safely merged from your pdf backups",
    )
    return any(m in t for m in placeholder_markers)

def is_generic_tape_title(title):
    t = (title or "").strip().lower()
    if not t:
        return True
    generic_markers = (
        "audio archive recording & family reflections",
        "personal dictation & family recollections",
    )
    return any(m in t for m in generic_markers)

def extract_rich_tape_summary_text(rec):
    """Return the fullest available summary text from a tape_summaries JSON record."""
    if not isinstance(rec, dict):
        return ""
    for k in ("formatted_details", "detailed_summary", "overall_summary", "summary"):
        val = rec.get(k)
        if isinstance(val, str) and val.strip() and not is_placeholder_tape_text(val):
            return val.strip()
    return ""

@st.cache_data
def load_database():
    with open(db_path, "r", encoding="utf-8") as f:
        db_data = json.load(f)

    raw_segs_by_tape = load_raw_whisper_segments_by_tape()
    whisper_summaries = load_whisper_transcript_summaries()
    clean_tapes = []
    seen_nums = set()
    raw_tapes = db_data.get("tape_catalog", [])
    catalog_by_num = {}

    all_tape_nums = set(whisper_summaries.keys())
    for t in raw_tapes:
        sid = str(t.get("source_id", "")).strip()
        if sid in ["Oral History 001", "Tape 0001"] or "grandmastump" in sid.lower() or "oral history 001" in t.get("title", "").lower():
            continue
        m = re.search(r'\d+', sid)
        if m:
            num = int(m.group(0))
            if num > 0:
                all_tape_nums.add(num)
                catalog_by_num[num] = t

    for t_num in sorted(all_tape_nums):
        if t_num in seen_nums:
            continue
        seen_nums.add(t_num)
        cat_rec = catalog_by_num.get(t_num) or {}
        auto_sum = whisper_summaries.get(t_num)

        rich_details = ""
        rich_title = ""
        rich_people = ""

        ai_sum_path = os.path.join(APP_DIR, "tape_summaries", f"Tape_{t_num:03d}.json")
        if os.path.isfile(ai_sum_path):
            try:
                with open(ai_sum_path, "r", encoding="utf-8") as _sf:
                    _srec = json.load(_sf)
                if isinstance(_srec, dict):
                    rich_details = extract_rich_tape_summary_text(_srec)
                    _hl = str(_srec.get("headline") or _srec.get("title") or "").strip()
                    if _hl and not is_generic_tape_title(_hl):
                        rich_title = f"Tape {t_num:03d} — {_hl}" if not _hl.lower().startswith(f"tape {t_num:03d}") else _hl
                    rich_people = str(_srec.get("people_and_places") or _srec.get("summary_details") or "").strip()
            except Exception:
                pass

        ai_sum = str(cat_rec.get("summary") or "").strip()
        if not rich_details and ai_sum and "Topics & Stories:" in ai_sum:
            rich_details = (
                ai_sum.replace("Topics & Stories:", "**Topics & Stories:**")
                .replace("People Mentioned:", "\n**People Mentioned:**")
                .replace("Places & Eras:", "\n**Places & Eras:**")
            )
        cat_details = str(cat_rec.get("key_conversational_details") or "").strip()
        if not rich_details and cat_details and not is_placeholder_tape_text(cat_details):
            rich_details = cat_details

        cat_title = str(cat_rec.get("title") or "").strip()
        if not rich_title and cat_title and not is_generic_tape_title(cat_title):
            rich_title = cat_title

        if not rich_people:
            rich_people = str(cat_rec.get("summary_details") or "").strip()

        tape_entry = {
            "source_id": f"Tape {t_num:03d}",
            "file_name": cat_rec.get("file_name") or f"Stump{t_num:03d}.mp3",
        }
        if t_num == 18:
            tape_entry["alternate_file_name"] = "GrandmaStumpHistory0001.mp3"

        if rich_details:
            ts_refs = build_timestamp_reference_block(raw_segs_by_tape.get(t_num, []), rich_details)
            combined_details = f"{rich_details}\n{ts_refs}".strip() if ts_refs else rich_details
            tape_entry["title"] = rich_title or (auto_sum["auto_title"] if auto_sum else f"Tape {t_num:03d}")
            tape_entry["summary_details"] = rich_people or (auto_sum["auto_people"] if auto_sum else "Lucille Pearl Robey Stump ('Pearl')")
            tape_entry["key_conversational_details"] = combined_details
        elif auto_sum:
            tape_entry["title"] = rich_title or auto_sum["auto_title"]
            tape_entry["summary_details"] = rich_people or auto_sum["auto_people"]
            tape_entry["key_conversational_details"] = auto_sum["auto_details"]
        else:
            tape_entry["title"] = rich_title or f"Tape {t_num:03d} — Audio Recording (Awaiting Transcript)"
            tape_entry["summary_details"] = rich_people or "Lucille Pearl Robey Stump ('Pearl')"
            tape_entry["key_conversational_details"] = f"*(No transcript or summary found yet for Tape {t_num:03d}.)*"

        clean_tapes.append(tape_entry)

    db_data["tape_catalog"] = clean_tapes
    return db_data

@st.cache_data(show_spinner=False)
def load_document_transcripts():
    lookup = {}
    search_dirs = [Path(APP_DIR) / "document_transcripts"]
    for drv_root in (Path.home() / "My Drive" / "Robey Stump Family Pictures", Path(r"G:\My Drive\Robey Stump Family Pictures"), Path(r"I:\My Drive\Robey Stump Family Pictures")):
        if drv_root.is_dir():
            for sub in ("document_transcripts", "Document_Transcripts", "transcripts", "Transcripts"):
                dp = drv_root / sub
                if dp.is_dir():
                    search_dirs.append(dp)
    for dpath in search_dirs:
        if not dpath.is_dir():
            continue
        for root, _, files in os.walk(dpath):
            for fname in sorted(files):
                if not fname.lower().endswith(".json"):
                    continue
                fpath = Path(root) / fname
                try:
                    rec = json.loads(fpath.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if not isinstance(rec, dict):
                    continue
                raw_fn = str(rec.get("file_name") or rec.get("filename") or "").strip()
                if not raw_fn:
                    rel_p = str(rec.get("relative_path") or "").strip()
                    if rel_p:
                        raw_fn = os.path.basename(rel_p)
                if not raw_fn and fpath.stem.lower().endswith((".tif", ".tiff", ".jpg", ".jpeg", ".png")):
                    raw_fn = fpath.stem
                text = str(rec.get("text") or rec.get("transcript") or rec.get("ocr_text") or "").strip()
                if raw_fn and text:
                    k_low = raw_fn.lower()
                    if k_low not in lookup or len(text) > len(lookup[k_low]):
                        lookup[k_low] = text
                    k_stem = os.path.splitext(k_low)[0]
                    if k_stem and k_stem not in lookup:
                        lookup[k_stem] = text
    pb_path = Path(APP_DIR) / "photo_backs_transcripts.json"
    if pb_path.is_file():
        try:
            pb_data = json.loads(pb_path.read_text(encoding="utf-8"))
            for v in (pb_data.values() if isinstance(pb_data, dict) else []):
                if isinstance(v, dict) and v.get("status") == "ok":
                    fn = str(v.get("filename") or os.path.basename(str(v.get("file") or ""))).strip().lower()
                    tx = str(v.get("transcript") or v.get("text") or "").strip()
                    if fn and tx and (fn not in lookup or len(tx) > len(lookup[fn])):
                        lookup[fn] = tx
        except Exception:
            pass
    return lookup

@st.cache_data(show_spinner=False)
def get_search_index_meta():
    """Read metadata counts from search_index.db if present."""
    if not os.path.exists(SEARCH_DB_PATH):
        return None
    try:
        conn = sqlite3.connect(SEARCH_DB_PATH)
        cur = conn.cursor()
        rows = dict(cur.execute("SELECT key, value FROM index_meta").fetchall())
        conn.close()
        return rows
    except Exception:
        return None

def build_fts_query(raw_query):
    """Convert natural user input into a safe SQLite FTS5 query string."""
    q = (raw_query or "").strip()
    if not q:
        return ""
    tokens = []
    for m in re.finditer(r'"([^"]+)"|([^\s]+)', q):
        phrase = m.group(1)
        word = m.group(2)
        if phrase:
            cleaned = " ".join(re.findall(r"[A-Za-z0-9]+", phrase))
            if cleaned:
                tokens.append(f'"{cleaned}"')
        elif word:
            cleaned_parts = re.findall(r"[A-Za-z0-9]+", word)
            for part in cleaned_parts:
                if len(part) >= 3:
                    tokens.append(f"{part}*")
                else:
                    tokens.append(part)
    return " ".join(tokens)

def safe_highlight_html(raw_snippet):
    """HTML-escape FTS5 snippet while converting our highlight markers to <mark>."""
    escaped = html.escape(raw_snippet or "")
    escaped = escaped.replace("__HL_START__", "<mark style='background:#facc15; color:#111827; padding:0 3px; border-radius:3px; font-weight:600;'>")
    escaped = escaped.replace("__HL_END__", "</mark>")
    return escaped

def find_latest_index_builder():
    """Find the newest build_search_index_v*.py script in APP_DIR."""
    preferred = Path(APP_DIR) / "build_search_index_v1.4.py"
    if preferred.is_file():
        return str(preferred)
    candidates = sorted(
        Path(APP_DIR).glob("build_search_index*.py"),
        key=lambda p: p.name.lower(),
        reverse=True,
    )
    return str(candidates[0]) if candidates else None

def _launch_minimized_console(cmd_args, cwd_dir):
    """Launch a command in a new Command Prompt window minimized to the taskbar."""
    creation_flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
    si = None
    if os.name == "nt" and hasattr(subprocess, "STARTUPINFO"):
        si = subprocess.STARTUPINFO()
        si.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 0x00000001)
        si.wShowWindow = 7  # SW_SHOWMINNOACTIVE: starts minimized without stealing focus
    return subprocess.Popen(
        cmd_args,
        cwd=cwd_dir,
        creationflags=creation_flags,
        startupinfo=si,
    )


def run_command_streaming(
    label,
    cmd_args,
    stdin_text=None,
    timeout_sec=None,
    status_placeholder=None,
    live_log_placeholder=None,
    step_idx=1,
    total_steps=1,
):
    """Run a child Python script or Windows .bat file with live stdout streaming."""
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    start_ts = time.time()
    recent_lines = []
    limit_note = f"limit: {int(timeout_sec // 60)} min" if timeout_sec else "no time limit"

    try:
        proc = subprocess.Popen(
            cmd_args,
            cwd=APP_DIR,
            stdin=subprocess.PIPE if stdin_text is not None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
        )
        if stdin_text is not None and proc.stdin is not None:
            try:
                proc.stdin.write(stdin_text)
                proc.stdin.close()
            except Exception:
                pass

        timed_out = False
        if proc.stdout is not None:
            for raw_line in iter(proc.stdout.readline, ""):
                elapsed = time.time() - start_ts
                if timeout_sec is not None and elapsed > timeout_sec:
                    timed_out = True
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except Exception:
                        proc.kill()
                    break

                clean_line = raw_line.strip()
                if clean_line:
                    recent_lines.append(clean_line)
                    if len(recent_lines) > 8:
                        recent_lines = recent_lines[-8:]

                    if status_placeholder is not None:
                        elapsed_lbl = format_mmss(elapsed)
                        status_placeholder.info(
                            f"**Step {step_idx}/{total_steps}: {label}** ({limit_note} · elapsed `{elapsed_lbl}`)\n\n"
                            f"Working on: `{clean_line[:110]}`"
                        )
                    if live_log_placeholder is not None:
                        live_log_placeholder.code("\n".join(recent_lines), language=None)

        rc = proc.wait()
        if timed_out:
            mins_lbl = f"{int(timeout_sec // 60)} min" if timeout_sec else "limit"
            return False, f"{label}: stopped at {mins_lbl} limit (progress saved)"
        if rc == 0:
            elapsed_lbl = format_mmss(time.time() - start_ts)
            return True, f"{label}: completed ({elapsed_lbl})"
        last_err = recent_lines[-1] if recent_lines else f"exit code {rc}"
        return False, f"{label}: {last_err[:120]}"
    except Exception as exc:
        return False, f"{label}: {exc}"

def run_pipeline_step_streaming(
    label,
    script_rel_name,
    stdin_text=None,
    timeout_sec=None,
    status_placeholder=None,
    live_log_placeholder=None,
    step_idx=1,
    total_steps=1,
):
    """Run a child Python script or Windows .bat file with live stdout/stderr streaming."""
    script_path = Path(APP_DIR) / script_rel_name
    if not script_path.is_file():
        return False, f"{label}: skipped ({script_rel_name} not found)"

    if script_path.suffix.lower() == ".bat":
        cmd_args = ["cmd.exe", "/c", str(script_path)]
    else:
        cmd_args = ['C:\\Users\\troyt\\AppData\\Local\\Programs\\Python\\Python312\\python.exe', "-u", str(script_path)]

    return run_command_streaming(
        label=label,
        cmd_args=cmd_args,
        stdin_text=stdin_text,
        timeout_sec=timeout_sec,
        status_placeholder=status_placeholder,
        live_log_placeholder=live_log_placeholder,
        step_idx=step_idx,
        total_steps=total_steps,
    )

def execute_maintenance_pipeline(
    steps,
    status_placeholder=None,
    progress_placeholder=None,
    live_log_placeholder=None,
    timeout_sec=None,
):
    """Run an ordered list of (label, script_name, stdin_text) steps with live progress bar & item readout."""
    logs = []
    all_ok = True
    total = len(steps)
    pbar = progress_placeholder.progress(0.0) if progress_placeholder is not None else None

    for idx, (lbl, s_name, s_in) in enumerate(steps, start=1):
        if pbar is not None:
            pbar.progress((idx - 1) / float(total))
        if status_placeholder is not None:
            limit_note = f"limit: {int(timeout_sec // 60)} min" if timeout_sec else "no time limit"
            status_placeholder.info(f"**Step {idx}/{total}: {lbl}** ({limit_note}) — starting...")
        ok, msg = run_pipeline_step_streaming(
            lbl,
            s_name,
            stdin_text=s_in,
            timeout_sec=timeout_sec,
            status_placeholder=status_placeholder,
            live_log_placeholder=live_log_placeholder,
            step_idx=idx,
            total_steps=total,
        )
        logs.append(msg)
        if not ok:
            all_ok = False
        if pbar is not None:
            pbar.progress(idx / float(total))

    st.cache_data.clear()
    return all_ok, logs

@st.cache_data(ttl=3600, show_spinner=False)
def _load_gdrive_audio_bytes(gdrive_uri: str) -> bytes:
    from google.oauth2 import service_account
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaIoBaseDownload

    file_id = gdrive_uri.split("gdrive://", 1)[1].split("#", 1)[0].strip()
    creds = service_account.Credentials.from_service_account_info(
        dict(st.secrets["gcp_service_account"]),
        scopes=["https://www.googleapis.com/auth/drive.readonly"],
    )
    drive = build("drive", "v3", credentials=creds, cache_discovery=False)
    request = drive.files().get_media(fileId=file_id)
    buf = io.BytesIO()
    downloader = MediaIoBaseDownload(buf, request)
    done = False
    while not done:
        _, done = downloader.next_chunk()
    return buf.getvalue()

def render_audio_with_timestamp(mp3_path, start_sec=0, autoplay=False):
    start_int = max(0, int(float(start_sec or 0)))
    audio_src = mp3_path
    if isinstance(mp3_path, str) and mp3_path.startswith("gdrive://"):
        try:
            audio_src = _load_gdrive_audio_bytes(mp3_path)
        except Exception as _e:
            st.warning(f"Could not load audio from Google Drive: {_e}")
            return
    elif not (isinstance(mp3_path, (bytes, bytearray)) or (isinstance(mp3_path, str) and os.path.exists(mp3_path))):
        st.caption("Audio file not available.")
        return

    try:
        st.audio(audio_src, start_time=start_int, autoplay=autoplay)
    except TypeError:
        try:
            st.audio(audio_src, start_time=start_int)
        except TypeError:
            st.audio(audio_src)


# -------------------------------------------------------------
# MUSEUM HOLD / MOVE-OUT & ONE-CLICK RESTORE ENGINE (v9.03)
# -------------------------------------------------------------
REMOVED_MUSEUM_DIR = os.path.join(APP_DIR, "Removed_From_Museum")
os.makedirs(REMOVED_MUSEUM_DIR, exist_ok=True)


def _sweep_stray_tape_artifacts(tape_num: int, bundle_dir: str = None, sweep_mp3: bool = False):
    """Automatically find and sweep any stray tape JSONs (and optional MP3s) out of active folders."""
    t_num = int(tape_num)
    num_str = f"{t_num:03d}"
    drive_root = _get_drive_museum_root()
    json_pat = re.compile(rf"^(?:tape|stump)[_\s-]*0*{t_num}[a-z]?(?:_.*)?\.json$", re.IGNORECASE)
    mp3_pat = re.compile(rf"^stump\s*0*{t_num}[a-z]?\.mp3$", re.IGNORECASE)

    search_dirs = [
        Path(APP_DIR) / "transcripts",
        Path(APP_DIR) / "tape_summaries",
        Path(APP_DIR) / "tape_verification_cache",
        Path(APP_DIR),
    ]
    if sweep_mp3:
        search_dirs.extend([Path(APP_DIR) / "TAPES", Path(APP_DIR) / "MP3"])
    if drive_root is not None:
        search_dirs.extend([drive_root / "transcripts", drive_root / "tape_summaries"])
        if sweep_mp3:
            search_dirs.extend([
                drive_root / "MP3",
                drive_root / "MP3" / "queue_dell",
                drive_root / "MP3" / "queue_worker1",
                drive_root / "MP3" / "queue_worker2",
            ])

    swept = []
    seen = set()
    for d in search_dirs:
        if not d.is_dir():
            continue
        for p in d.iterdir():
            if not p.is_file():
                continue
            is_match = bool(json_pat.match(p.name)) or (sweep_mp3 and bool(mp3_pat.match(p.name)))
            if not is_match:
                continue
            norm_p = os.path.normcase(os.path.abspath(str(p)))
            if norm_p in seen:
                continue
            seen.add(norm_p)

            target_dir = bundle_dir or os.path.join(
                REMOVED_MUSEUM_DIR, f"Tape_{num_str}_stray_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
            )
            os.makedirs(target_dir, exist_ok=True)
            dst_path = os.path.join(target_dir, p.name)
            if os.path.exists(dst_path):
                stem, ext = os.path.splitext(p.name)
                dst_path = os.path.join(target_dir, f"{stem}_stray_{len(swept)+1}{ext}")
            orig_abs = os.path.abspath(str(p))
            shutil.move(orig_abs, dst_path)
            swept.append({
                "role": "audio_mp3" if p.suffix.lower() == ".mp3" else "tape_json",
                "file_name": os.path.basename(dst_path),
                "original_path": orig_abs,
            })
    return swept


def _purge_search_index_rows(item_ids=None, file_names=None):
    """Remove matching rows from search_index.db immediately so moved-out items vanish from search."""
    if not os.path.exists(SEARCH_DB_PATH):
        return 0
    ids_low = {str(x).strip().lower() for x in (item_ids or []) if str(x).strip()}
    fns_low = {str(x).strip().lower() for x in (file_names or []) if str(x).strip()}
    if not ids_low and not fns_low:
        return 0
    removed_cnt = 0
    try:
        conn = sqlite3.connect(SEARCH_DB_PATH)
        cur = conn.cursor()
        rows = cur.execute("SELECT rowid, item_id, file_name FROM archive_fts").fetchall()
        del_rowids = []
        for r_id, iid, fn in rows:
            iid_l = str(iid or "").strip().lower()
            fn_l = str(fn or "").strip().lower()
            if (iid_l and iid_l in ids_low) or (fn_l and fn_l in fns_low):
                del_rowids.append((r_id,))
        if del_rowids:
            cur.executemany("DELETE FROM archive_fts WHERE rowid = ?", del_rowids)
            conn.commit()
            removed_cnt = len(del_rowids)
        conn.close()
    except Exception:
        pass
    return removed_cnt


def _restore_search_index_rows(fts_rows):
    """Re-insert saved archive_fts rows when an item is put back into the museum."""
    if not fts_rows or not os.path.exists(SEARCH_DB_PATH):
        return 0
    restored_cnt = 0
    try:
        conn = sqlite3.connect(SEARCH_DB_PATH)
        cur = conn.cursor()
        for r in fts_rows:
            if not isinstance(r, dict):
                continue
            cur.execute(
                """
                INSERT INTO archive_fts (
                    item_type, item_id, file_name, file_path, group_label,
                    start_sec, end_sec, title, people_or_tags, body_text
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    r.get("item_type", ""),
                    r.get("item_id", ""),
                    r.get("file_name", ""),
                    r.get("file_path", ""),
                    r.get("group_label", ""),
                    float(r.get("start_sec") or 0.0),
                    float(r.get("end_sec") or 0.0),
                    r.get("title", ""),
                    r.get("people_or_tags", ""),
                    r.get("body_text", ""),
                ),
            )
            restored_cnt += 1
        conn.commit()
        conn.close()
    except Exception:
        pass
    return restored_cnt


def _snapshot_search_index_rows(item_ids=None, file_names=None):
    """Capture archive_fts rows before deleting so Put Back restores search instantly."""
    if not os.path.exists(SEARCH_DB_PATH):
        return []
    ids_low = {str(x).strip().lower() for x in (item_ids or []) if str(x).strip()}
    fns_low = {str(x).strip().lower() for x in (file_names or []) if str(x).strip()}
    if not ids_low and not fns_low:
        return []
    snaps = []
    try:
        conn = sqlite3.connect(SEARCH_DB_PATH)
        cur = conn.cursor()
        rows = cur.execute(
            """
            SELECT item_type, item_id, file_name, file_path, group_label,
                   start_sec, end_sec, title, people_or_tags, body_text
            FROM archive_fts
            """
        ).fetchall()
        for r in rows:
            iid_l = str(r[1] or "").strip().lower()
            fn_l = str(r[2] or "").strip().lower()
            if (iid_l and iid_l in ids_low) or (fn_l and fn_l in fns_low):
                snaps.append({
                    "item_type": r[0], "item_id": r[1], "file_name": r[2], "file_path": r[3],
                    "group_label": r[4], "start_sec": r[5], "end_sec": r[6], "title": r[7],
                    "people_or_tags": r[8], "body_text": r[9],
                })
        conn.close()
    except Exception:
        pass
    return snaps


def move_tape_out_of_museum(tape_num: int, reason_note: str = "", include_labels: bool = False):
    """Move a tape's MP3(s), transcript/summary JSONs, and DB entry into Removed_From_Museum in native formats."""
    t_num = int(tape_num)
    num_str = f"{t_num:03d}"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    bundle_dir = os.path.join(REMOVED_MUSEUM_DIR, f"Tape_{num_str}_{stamp}")
    os.makedirs(bundle_dir, exist_ok=True)

    backup_dir = os.path.join(APP_DIR, "backups")
    os.makedirs(backup_dir, exist_ok=True)

    moved_files = []
    seen_src = set()

    def _move_file_record(src_path, role_tag):
        if not src_path or not os.path.isfile(src_path):
            return
        norm_s = os.path.normcase(os.path.abspath(src_path))
        if norm_s in seen_src:
            return
        seen_src.add(norm_s)
        bname = os.path.basename(src_path)
        dst_path = os.path.join(bundle_dir, bname)
        if os.path.exists(dst_path):
            stem, ext = os.path.splitext(bname)
            dst_path = os.path.join(bundle_dir, f"{stem}_{len(moved_files)+1}{ext}")
        shutil.move(src_path, dst_path)
        moved_files.append({
            "role": role_tag,
            "file_name": os.path.basename(dst_path),
            "original_path": os.path.abspath(src_path),
        })

    matched_audio, matched_labels = get_grouped_tape_media(t_num)
    for a in matched_audio:
        _move_file_record(a.get("path"), "audio_mp3")

    drive_root = _get_drive_museum_root()
    extra_mp3_dirs = [Path(APP_DIR) / "TAPES", Path(APP_DIR) / "MP3"]
    if drive_root is not None:
        extra_mp3_dirs.extend([
            drive_root / "MP3",
            drive_root / "MP3" / "queue_dell",
            drive_root / "MP3" / "queue_worker1",
            drive_root / "MP3" / "queue_worker2",
        ])
    mp3_pat = re.compile(rf"^stump\s*0*{t_num}[a-z]?\.mp3$", re.IGNORECASE)
    for d in extra_mp3_dirs:
        if d.is_dir():
            for p in d.iterdir():
                if p.is_file() and mp3_pat.match(p.name):
                    _move_file_record(str(p), "audio_mp3")

    if include_labels:
        for lbl in matched_labels:
            _move_file_record(lbl.get("source"), "label_image")

    json_pat = re.compile(rf"^(?:tape|stump)[_\s-]*0*{t_num}[a-z]?(?:_.*)?\.json$", re.IGNORECASE)
    json_dirs = [
        Path(APP_DIR) / "transcripts",
        Path(APP_DIR) / "tape_summaries",
        Path(APP_DIR) / "tape_verification_cache",
        Path(APP_DIR),
    ]
    if drive_root is not None:
        json_dirs.extend([drive_root / "transcripts", drive_root / "tape_summaries"])
    for jd in json_dirs:
        if jd.is_dir():
            for p in jd.iterdir():
                if p.is_file() and json_pat.match(p.name):
                    _move_file_record(str(p), "tape_json")

    removed_db_records = []
    if os.path.isfile(db_path):
        with open(db_path, "r", encoding="utf-8") as f:
            db_obj = json.load(f)
        raw_tapes = db_obj.get("tape_catalog") or []
        kept_tapes = []
        for rec in raw_tapes:
            if not isinstance(rec, dict):
                kept_tapes.append(rec)
                continue
            sid = str(rec.get("source_id") or "").strip()
            if not isinstance(rec, dict):
                continue
            fn = str(rec.get("file_name") or "").strip().lower()
            m_sid = re.search(r"\d+", sid)
            sid_num = int(m_sid.group(0)) if m_sid else None
            if sid_num == t_num or re.match(rf"^stump\s*0*{t_num}[a-z]?\.mp3$", fn):
                removed_db_records.append(rec)
            else:
                kept_tapes.append(rec)
        if removed_db_records:
            with open(os.path.join(backup_dir, f"lucille_stump_museum_database_v2_{stamp}.json"), "w", encoding="utf-8") as bf:
                json.dump(db_obj, bf, indent=2, ensure_ascii=False)
            db_obj["tape_catalog"] = kept_tapes
            with open(db_path, "w", encoding="utf-8") as f:
                json.dump(db_obj, f, indent=2, ensure_ascii=False)

    target_ids = [f"Tape {num_str}", f"Tape {t_num}"]
    target_fns = [f"Stump{num_str}.mp3", f"Stump{t_num}.mp3", f"Tape_{num_str}.json", f"Stump{num_str}.json"]
    for mf in moved_files:
        target_fns.append(mf["file_name"])
    fts_snap = _snapshot_search_index_rows(item_ids=target_ids, file_names=target_fns)
    _purge_search_index_rows(item_ids=target_ids, file_names=target_fns)

    # Automatic verification pass: sweep any remaining stray JSON/MP3 files for this tape
    extra_swept = _sweep_stray_tape_artifacts(t_num, bundle_dir=bundle_dir, sweep_mp3=True)
    if extra_swept:
        moved_files.extend(extra_swept)

    manifest = {
        "bundle_id": os.path.basename(bundle_dir),
        "kind": "tape",
        "item_label": f"Tape {num_str}",
        "tape_num": t_num,
        "moved_at": datetime.now().isoformat(timespec="seconds"),
        "reason_note": (reason_note or "").strip() or "Moved out of active museum",
        "moved_files": moved_files,
        "db_section": "tape_catalog",
        "db_records": removed_db_records,
        "fts_rows": fts_snap,
    }
    with open(os.path.join(bundle_dir, "manifest.json"), "w", encoding="utf-8") as mf_out:
        json.dump(manifest, mf_out, indent=2, ensure_ascii=False)

    return True, (
        f"Moved Tape {num_str} out of museum ({len(moved_files)} file(s) preserved in native format; "
        f"verified 0 stray files left in active folders)."
    )


def move_scan_group_out_of_museum(group: dict, item_label: str = "Photo", reason_note: str = ""):
    """Move a photo or document (including front + A/B/C back scans and transcript JSONs) to Removed_From_Museum."""
    primary = group.get("primary") or {}
    pf_name = primary.get("file_name") or "item"
    stem_clean = re.sub(r"[^A-Za-z0-9_-]+", "_", os.path.splitext(pf_name)[0]).strip("_") or "item"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    bundle_dir = os.path.join(REMOVED_MUSEUM_DIR, f"{item_label}_{stem_clean}_{stamp}")
    os.makedirs(bundle_dir, exist_ok=True)

    backup_dir = os.path.join(APP_DIR, "backups")
    os.makedirs(backup_dir, exist_ok=True)

    moved_files = []
    seen_src = set()
    all_recs = [primary] + [r for _, r in sorted((group.get("suffixes") or {}).items())]
    target_fnames_low = set()

    def _move_scan_file(src_path, role_tag):
        if not src_path or not os.path.isfile(src_path):
            return
        norm_s = os.path.normcase(os.path.abspath(src_path))
        if norm_s in seen_src:
            return
        seen_src.add(norm_s)
        bname = os.path.basename(src_path)
        dst_path = os.path.join(bundle_dir, bname)
        if os.path.exists(dst_path):
            st_n, ex_n = os.path.splitext(bname)
            dst_path = os.path.join(bundle_dir, f"{st_n}_{len(moved_files)+1}{ex_n}")
        shutil.move(src_path, dst_path)
        moved_files.append({
            "role": role_tag,
            "file_name": os.path.basename(dst_path),
            "original_path": os.path.abspath(src_path),
        })

    for rec in all_recs:
        fn = rec.get("file_name") or ""
        if fn:
            target_fnames_low.add(fn.lower())
        _move_scan_file(rec.get("full_path"), "scan_image")

    docs_dir = Path(APP_DIR) / "document_transcripts"
    if docs_dir.is_dir():
        for jf in docs_dir.glob("*.json"):
            try:
                jobj = json.loads(jf.read_text(encoding="utf-8"))
                jfn = str(jobj.get("file_name") or "").strip().lower() if isinstance(jobj, dict) else ""
                if jfn in target_fnames_low or any(os.path.splitext(x)[0] == jf.stem.lower() for x in target_fnames_low):
                    _move_scan_file(str(jf), "doc_transcript_json")
            except Exception:
                pass

    removed_db_records = []
    if os.path.isfile(db_path):
        with open(db_path, "r", encoding="utf-8") as f:
            db_obj = json.load(f)
        raw_photos = db_obj.get("photo_catalog") or []
        kept_photos = []
        for prec in raw_photos:
            if isinstance(prec, dict) and str(prec.get("file_name") or "").strip().lower() in target_fnames_low:
                removed_db_records.append(prec)
            else:
                kept_photos.append(prec)
        if removed_db_records:
            with open(os.path.join(backup_dir, f"lucille_stump_museum_database_v2_{stamp}.json"), "w", encoding="utf-8") as bf:
                json.dump(db_obj, bf, indent=2, ensure_ascii=False)
            db_obj["photo_catalog"] = kept_photos
            with open(db_path, "w", encoding="utf-8") as f:
                json.dump(db_obj, f, indent=2, ensure_ascii=False)

    all_fns = list(target_fnames_low) + [m["file_name"] for m in moved_files]
    fts_snap = _snapshot_search_index_rows(file_names=all_fns)
    _purge_search_index_rows(file_names=all_fns)

    manifest = {
        "bundle_id": os.path.basename(bundle_dir),
        "kind": "scan",
        "item_label": f"{item_label}: {pf_name}",
        "moved_at": datetime.now().isoformat(timespec="seconds"),
        "reason_note": (reason_note or "").strip() or "Moved out of active museum",
        "moved_files": moved_files,
        "db_section": "photo_catalog",
        "db_records": removed_db_records,
        "fts_rows": fts_snap,
    }
    with open(os.path.join(bundle_dir, "manifest.json"), "w", encoding="utf-8") as mf_out:
        json.dump(manifest, mf_out, indent=2, ensure_ascii=False)

    return True, f"Moved {pf_name} out of museum ({len(moved_files)} file(s) preserved in native format)."


def list_held_museum_bundles():
    """Return plain-English summary entries for all items currently in Removed_From_Museum."""
    bundles = []
    if not os.path.isdir(REMOVED_MUSEUM_DIR):
        return bundles
    for entry_name in sorted(os.listdir(REMOVED_MUSEUM_DIR), reverse=True):
        bdir = os.path.join(REMOVED_MUSEUM_DIR, entry_name)
        if not os.path.isdir(bdir):
            continue
        mpath = os.path.join(bdir, "manifest.json")
        manifest = {}
        if os.path.isfile(mpath):
            try:
                with open(mpath, "r", encoding="utf-8") as f:
                    manifest = json.load(f)
            except Exception:
                manifest = {}
        files_in_dir = [
            fn for fn in sorted(os.listdir(bdir))
            if fn.lower() != "manifest.json" and os.path.isfile(os.path.join(bdir, fn))
        ]
        bundles.append({
            "bundle_id": entry_name,
            "bundle_dir": bdir,
            "kind": manifest.get("kind", "item"),
            "item_label": manifest.get("item_label") or entry_name,
            "moved_at": manifest.get("moved_at", ""),
            "reason_note": manifest.get("reason_note", "Moved out of active museum"),
            "moved_files": manifest.get("moved_files", []),
            "files_on_disk": files_in_dir,
            "manifest": manifest,
        })
    return bundles


def restore_held_bundle(bundle_dir: str, reimport_media_only: bool = False):
    """Put a held bundle right back where it came from (full restore or media-only for fresh re-import)."""
    if not os.path.isdir(bundle_dir):
        return False, "Hold folder not found."
    mpath = os.path.join(bundle_dir, "manifest.json")
    manifest = {}
    if os.path.isfile(mpath):
        try:
            with open(mpath, "r", encoding="utf-8") as f:
                manifest = json.load(f)
        except Exception:
            manifest = {}

    restored_count = 0
    for f_rec in manifest.get("moved_files") or []:
        role = f_rec.get("role", "")
        if reimport_media_only and role not in ("audio_mp3", "scan_image", "label_image"):
            continue
        bname = f_rec.get("file_name") or ""
        orig_p = f_rec.get("original_path") or ""
        src_p = os.path.join(bundle_dir, bname)
        if not os.path.isfile(src_p) or not orig_p:
            continue
        os.makedirs(os.path.dirname(orig_p), exist_ok=True)
        if os.path.exists(orig_p):
            os.remove(src_p)
        else:
            shutil.move(src_p, orig_p)
        restored_count += 1

    if not reimport_media_only:
        db_sec = manifest.get("db_section")
        db_recs = manifest.get("db_records") or []
        if db_sec and db_recs and os.path.isfile(db_path):
            backup_dir = os.path.join(APP_DIR, "backups")
            os.makedirs(backup_dir, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            with open(db_path, "r", encoding="utf-8") as f:
                db_obj = json.load(f)
            with open(os.path.join(backup_dir, f"lucille_stump_museum_database_v2_{stamp}.json"), "w", encoding="utf-8") as bf:
                json.dump(db_obj, bf, indent=2, ensure_ascii=False)
            lst = db_obj.setdefault(db_sec, [])
            lst.extend(db_recs)
            with open(db_path, "w", encoding="utf-8") as f:
                json.dump(db_obj, f, indent=2, ensure_ascii=False)
        _restore_search_index_rows(manifest.get("fts_rows") or [])

    remaining = [x for x in os.listdir(bundle_dir) if x.lower() != "manifest.json"]
    if not remaining:
        try:
            if os.path.isfile(mpath):
                os.remove(mpath)
            os.rmdir(bundle_dir)
        except Exception:
            pass

    if reimport_media_only:
        swept_note = ""
        if manifest.get("kind") == "tape" and manifest.get("tape_num") is not None:
            strays = _sweep_stray_tape_artifacts(
                int(manifest["tape_num"]),
                bundle_dir=bundle_dir if os.path.isdir(bundle_dir) else None,
                sweep_mp3=False,
            )
            if strays:
                swept_note = f" Swept {len(strays)} stray old JSON(s) into hold so Whisper starts 100% fresh."
            else:
                swept_note = " Verified: 0 old JSONs in transcripts/summaries."
        return True, (
            f"Returned {restored_count} media file(s) to intake folders — run Step 2 or Step 3 to process fresh!{swept_note}"
        )
    return True, f"Put '{manifest.get('item_label', 'item')}' right back into the museum ({restored_count} file(s) restored)."

db = load_database()
doc_transcript_lookup = load_document_transcripts()

tape_by_num = {}
for _t in db.get("tape_catalog", []):
    _m = re.search(r'\d+', str(_t.get("source_id", "")))
    if _m:
        tape_by_num[int(_m.group(0))] = _t

def extract_tape_number(item_id="", file_name=""):
    for val in (item_id, file_name):
        m = re.search(r'(\d+)', str(val or ""))
        if m:
            num = int(m.group(0))
            if num > 0:
                return num
    return None

def group_search_rows_by_conversation(rows, active_query):
    """Consolidate repeated hits within the same tape into a single conversation card."""
    grouped = []
    tape_positions = {}
    segs_by_tape = load_raw_whisper_segments_by_tape()

    for row in rows:
        itype = row.get("item_type")
        if itype in ("tape_summary", "audio_passage"):
            t_num = extract_tape_number(row.get("item_id"), row.get("file_name"))
            conv_key = f"tape_{t_num}" if t_num else f"tape_raw_{row.get('item_id')}_{row.get('file_name')}"
            if conv_key not in tape_positions:
                tape_rec = tape_by_num.get(t_num, {}) if t_num else {}
                ts_block = build_query_matched_timestamp_block(segs_by_tape.get(t_num, []), active_query, max_refs=6) if t_num else ""
                entry = {
                    "kind": "tape_conversation",
                    "tape_num": t_num,
                    "item_id": row.get("item_id") or (f"Tape {t_num:03d}" if t_num else "Tape"),
                    "file_name": row.get("file_name") or (f"Stump{t_num:03d}.mp3" if t_num else ""),
                    "title": tape_rec.get("title") or row.get("title") or row.get("item_id") or "Tape",
                    "title_snip": row.get("title_snip") or "",
                    "summary_snip": row.get("body_snip") if itype == "tape_summary" else "",
                    "passage_snips": [row.get("body_snip")] if itype == "audio_passage" and row.get("body_snip") else [],
                    "ts_block": ts_block,
                }
                tape_positions[conv_key] = len(grouped)
                grouped.append(entry)
            else:
                g_entry = grouped[tape_positions[conv_key]]
                if itype == "tape_summary" and not g_entry["summary_snip"] and row.get("body_snip"):
                    g_entry["summary_snip"] = row["body_snip"]
                elif itype == "audio_passage" and row.get("body_snip") and len(g_entry["passage_snips"]) < 3:
                    g_entry["passage_snips"].append(row["body_snip"])
        else:
            grouped.append({
                "kind": "other",
                "row": row,
            })
    return grouped

# -------------------------------------------------------------
# QUICK CORRECTION & APPROVAL LOG SYSTEM (v8.81)
# -------------------------------------------------------------
CORRECTIONS_LOG_PATH = os.path.join(APP_DIR, "corrections_log.json")

def load_corrections_log():
    if not os.path.exists(CORRECTIONS_LOG_PATH):
        return []
    try:
        with open(CORRECTIONS_LOG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []

def save_corrections_log(entries):
    with open(CORRECTIONS_LOG_PATH, "w", encoding="utf-8") as f:
        json.dump(entries, f, indent=2, ensure_ascii=False)

def _remember_recent_item(label: str):
    lbl = (label or "").strip()
    if not lbl:
        return
    st.session_state["last_viewed_archive_item"] = lbl
    recents = st.session_state.setdefault("recent_archive_items", [])
    if lbl in recents:
        recents.remove(lbl)
    recents.insert(0, lbl)
    del recents[25:]


def get_current_viewed_item_hint():
    """Auto-detect the filename or tape ID currently open on screen to pre-fill the sidebar correction box."""
    s_ctx = st.session_state.get("search_detail_view")
    if isinstance(s_ctx, dict):
        if s_ctx.get("kind") == "tape" and s_ctx.get("tape_num"):
            val = f"Tape {int(s_ctx['tape_num']):03d}"
            _remember_recent_item(val)
            return val
        if s_ctx.get("kind") == "scan":
            tgt = s_ctx.get("target") or {}
            grp = tgt.get("group") or {}
            sufs = sorted((grp.get("suffixes") or {}).keys())
            val = grp["suffixes"][sufs[0]].get("file_name", "") if sufs else tgt.get("primary_name", "")
            if val:
                _remember_recent_item(val)
                return val
    # Check any active modal / enlargement keys in session_state
    for k, v in st.session_state.items():
        if not v or not isinstance(k, str):
            continue
        kl = k.lower()
        if any(tok in kl for tok in ("enlarge", "modal", "detail", "lightbox", "selected_photo", "active_photo", "active_tape")):
            if isinstance(v, str) and (v.lower().endswith((".tif", ".tiff", ".jpg", ".jpeg", ".png", ".mp3")) or v.lower().startswith("tape ")):
                _remember_recent_item(v)
                return v
            if isinstance(v, int) and "tape" in kl and v > 0:
                val = f"Tape {v:03d}"
                _remember_recent_item(val)
                return val
    if detail_id_from_url:
        for plist in (classified_photos, doc_photos):
            _, lkp = build_grouped_records(plist, filter_decade=None, query="")
            if detail_id_from_url in lkp:
                grp = lkp[detail_id_from_url]
                sufs = sorted((grp.get("suffixes") or {}).keys())
                val = grp["suffixes"][sufs[0]].get("file_name", "") if sufs else grp["primary"].get("file_name", "")
                if val:
                    _remember_recent_item(val)
                    return val
    return st.session_state.get("last_viewed_archive_item", "")

def _sync_pb_json(rl,rs,m,rt,uf):
    pb=os.path.join(APP_DIR,"photo_backs_transcripts.json")
    if not os.path.isfile(pb): return
    d=json.load(open(pb,encoding="utf-8"))
    if isinstance(d,dict) and _patch_pb_dict(d,rl,rs,m,rt): json.dump(d,open(pb,"w",encoding="utf-8"),indent=2,ensure_ascii=False); uf.append("photo_backs_transcripts.json")

def _patch_pb_item(v,m,rt):
    c=False
    for f in ("transcript","text","ocr_text"):
        if isinstance(v.get(f),str) and m=="Replace Transcript / Summary Text" and rt.strip(): v[f]=rt.strip(); c=True
    return c

def _patch_pb_dict(d,rl,rs,m,rt):
    c=False; ww,rw=_split_find_replace_pair(rt); bs=re.sub(r"[a-z]+$","",rs); st={rs,bs,bs+"a"}
    for k,v in d.items():
        if isinstance(v,dict):
            fn=os.path.basename(str(v.get("filename") or v.get("file") or k)).strip().lower()
            if fn==rl or os.path.splitext(fn)[0] in st:
                for f in ("transcript","text","ocr_text"):
                    if isinstance(v.get(f),str) and m=="Replace Transcript / Summary Text" and rt.strip(): v[f]=rt.strip(); c=True
                    if isinstance(v.get(f),str) and m=="Find & Replace Word/Name" and ww and rw: v[f]=re.sub(r"\b"+re.escape(ww)+r"\b",rw,v[f],flags=re.I); c=True
    return c

def _split_find_replace_pair(raw_val: str):
    s = (raw_val or "").strip()
    if "|||" in s:
        a, b = s.split("|||", 1)
        return a.strip(), b.strip()
    if "->" in s:
        a, b = s.split("->", 1)
        return a.strip(), b.strip()
    return s, ""


def _patch_pb_dict(d,rl,rs,m,rt):
    c=False; bs=re.sub(r"[a-z]+$","",rs); st={rs,bs,bs+"a"}
    for k,v in d.items():
        if not isinstance(v,dict): continue
        fn=os.path.basename(str(v.get("filename") or v.get("file") or k)).strip().lower()
        if fn==rl or os.path.splitext(fn)[0] in st: c=_patch_pb_item(v,m,rt) or c
    return c

def apply_correction_to_files(target_ref, action_mode, problem_note, replacement_text, snap_id: str = None):
    """Backup target JSONs and apply an approved text replacement or word removal to document_transcripts / master JSON."""
    ref_clean = (target_ref or "").strip()
    if not ref_clean:
        return False, "No target filename or Tape ID provided."

    backup_dir = os.path.join(APP_DIR, "backups")
    os.makedirs(backup_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if snap_id:
        _pre_oneoff = [db_path]
        for _sd in ("tape_summaries", "transcripts", "document_transcripts"):
            _sdp = os.path.join(APP_DIR, _sd)
            if os.path.isdir(_sdp):
                for _fn in os.listdir(_sdp):
                    if _fn.lower().endswith(".json"):
                        _pre_oneoff.append(os.path.join(_sdp, _fn))
        _create_correction_snapshot(snap_id, _pre_oneoff)
    updated_files = []

    tape_m = re.match(r"^(?:tape|stump)\s*0*(\d+)(?:\.mp3)?$", ref_clean, re.IGNORECASE)
    if tape_m:
        t_num = int(tape_m.group(1))
        tape_json_path = os.path.join(APP_DIR, "tape_summaries", f"Tape_{t_num:03d}.json")
        if os.path.isfile(tape_json_path):
            with open(tape_json_path, "r", encoding="utf-8") as f:
                t_rec = json.load(f)
            with open(os.path.join(backup_dir, f"Tape_{t_num:03d}_{stamp}.json"), "w", encoding="utf-8") as bf:
                json.dump(t_rec, bf, indent=2, ensure_ascii=False)

            if action_mode == "Replace Transcript / Summary Text" and replacement_text.strip():
                t_rec["overall_summary"] = replacement_text.strip()
                dur_s = format_mmss(t_rec.get("duration_sec", 0))
                wc = int(t_rec.get("word_count", 0))
                t_rec["formatted_details"] = f"🎙️ **Overall Summary** (~{dur_s} · {wc:,} words)\n\n{replacement_text.strip()}"
            elif action_mode == "Remove Misread Word/Name" and replacement_text.strip():
                pat = re.compile(r"\b" + re.escape(replacement_text.strip()) + r"\b", re.IGNORECASE)
                for k in ("headline", "people_and_places", "overall_summary", "formatted_details", "label_note"):
                    if isinstance(t_rec.get(k), str):
                        t_rec[k] = re.sub(r"\s{2,}", " ", pat.sub("[illegible]", t_rec[k])).strip()

            with open(tape_json_path, "w", encoding="utf-8") as f:
                json.dump(t_rec, f, indent=2, ensure_ascii=False)
            updated_files.append(f"tape_summaries/Tape_{t_num:03d}.json")
        raw_t_path = os.path.join(APP_DIR, "transcripts", f"Tape_{t_num:03d}.json")
        if os.path.isfile(raw_t_path) and action_mode == "Find & Replace Word/Name":
            wrong_w, right_w = _split_find_replace_pair(replacement_text)
            if wrong_w and right_w:
                with open(raw_t_path, "r", encoding="utf-8") as rf:
                    raw_obj = json.load(rf)
                with open(os.path.join(backup_dir, f"raw_Tape_{t_num:03d}_{stamp}.json"), "w", encoding="utf-8") as bf:
                    json.dump(raw_obj, bf, indent=2, ensure_ascii=False)
                pat = re.compile(r"\b" + re.escape(wrong_w) + r"\b", re.IGNORECASE)
                raw_changed = False
                if isinstance(raw_obj.get("text"), str):
                    new_t = pat.sub(right_w, raw_obj["text"])
                    if new_t != raw_obj["text"]:
                        raw_obj["text"] = new_t
                        raw_changed = True
                for seg in raw_obj.get("segments") or []:
                    if isinstance(seg, dict) and isinstance(seg.get("text"), str):
                        new_st = pat.sub(right_w, seg["text"])
                        if new_st != seg["text"]:
                            seg["text"] = new_st
                            raw_changed = True
                if raw_changed:
                    with open(raw_t_path, "w", encoding="utf-8") as rf:
                        json.dump(raw_obj, rf, indent=2, ensure_ascii=False)
                    updated_files.append(f"transcripts/Tape_{t_num:03d}.json")

        if os.path.isfile(db_path):
            with open(db_path, "r", encoding="utf-8") as f:
                db_obj = json.load(f)
            with open(os.path.join(backup_dir, f"lucille_stump_museum_database_v2_{stamp}.json"), "w", encoding="utf-8") as bf:
                json.dump(db_obj, bf, indent=2, ensure_ascii=False)
            for item in db_obj.get("tape_catalog") or []:
                if str(item.get("source_id", "")).strip().lower() == f"tape {t_num:03d}".lower():
                    if action_mode == "Find & Replace Word/Name":
                        wrong_w, right_w = _split_find_replace_pair(replacement_text)
                        if wrong_w and right_w:
                            pat = re.compile(r"\b" + re.escape(wrong_w) + r"\b", re.IGNORECASE)
                            for k in ("title", "summary_details", "summary", "key_conversational_details"):
                                if isinstance(item.get(k), str):
                                    item[k] = re.sub(r"\s{2,}", " ", pat.sub(right_w, item[k])).strip()
                    elif action_mode == "Replace Transcript / Summary Text" and replacement_text.strip():
                        item["summary"] = replacement_text.strip()
                        item["key_conversational_details"] = replacement_text.strip()
                    elif action_mode == "Remove Misread Word/Name" and replacement_text.strip():
                        pat = re.compile(r"\b" + re.escape(replacement_text.strip()) + r"\b", re.IGNORECASE)
                        for k in ("title", "summary_details", "summary", "key_conversational_details"):
                            if isinstance(item.get(k), str):
                                item[k] = re.sub(r"\s{2,}", " ", pat.sub("[illegible]", item[k])).strip()
                    updated_files.append("lucille_stump_museum_database_v2.json")
            with open(db_path, "w", encoding="utf-8") as f:
                json.dump(db_obj, f, indent=2, ensure_ascii=False)

        if updated_files:
            return True, f"Updated {', '.join(updated_files)}"
        return False, f"Could not find Tape {t_num:03d} JSON files to update."

    ref_low = ref_clean.lower()
    ref_stem_low = os.path.splitext(ref_low)[0]
    docs_dir = os.path.join(APP_DIR, "document_transcripts")
    if os.path.isdir(docs_dir):
        for jf in os.listdir(docs_dir):
            if not jf.lower().endswith(".json"):
                continue
            jpath = os.path.join(docs_dir, jf)
            try:
                with open(jpath, "r", encoding="utf-8") as f:
                    rec = json.load(f)
            except Exception:
                continue
            if not isinstance(rec, dict):
                continue
            fn = str(rec.get("file_name") or "").strip().lower()
            fn_stem = os.path.splitext(fn)[0]
            if fn == ref_low or fn_stem in {ref_stem_low, re.sub(r"[a-z]+$","",ref_stem_low)}:
                with open(os.path.join(backup_dir, f"{jf}_{stamp}.bak.json"), "w", encoding="utf-8") as bf:
                    json.dump(rec, bf, indent=2, ensure_ascii=False)
                old_txt = str(rec.get("text") or "")
                if action_mode == "Find & Replace Word/Name":
                    wrong_w, right_w = _split_find_replace_pair(replacement_text)
                    if wrong_w and right_w:
                        pat = re.compile(r"\b" + re.escape(wrong_w) + r"\b", re.IGNORECASE)
                        rec["text"] = re.sub(r"\s{2,}", " ", pat.sub(right_w, old_txt)).strip()
                elif action_mode == "Replace Transcript / Summary Text" and replacement_text.strip():
                    rec["text"] = replacement_text.strip()
                elif action_mode == "Remove Misread Word/Name" and replacement_text.strip():
                    pat = re.compile(r"\b" + re.escape(replacement_text.strip()) + r"\b", re.IGNORECASE)
                    rec["text"] = re.sub(r"\s{2,}", " ", pat.sub("[illegible]", old_txt)).strip()
                rec["manually_corrected_at"] = datetime.now().isoformat(timespec="seconds")
                if problem_note.strip():
                    rec["correction_note"] = problem_note.strip()
                with open(jpath, "w", encoding="utf-8") as f:
                    json.dump(rec, f, indent=2, ensure_ascii=False)
                updated_files.append(f"document_transcripts/{jf}")

    if os.path.isfile(db_path):
        with open(db_path, "r", encoding="utf-8") as f:
            db_obj = json.load(f)
        db_changed = False
        for p in db_obj.get("photo_catalog") or []:
            if not isinstance(p, dict):
                continue
            fn = str(p.get("file_name") or "").strip().lower()
            fn_stem = os.path.splitext(fn)[0]
            if fn == ref_low or fn_stem == ref_stem_low:
                if not db_changed:
                    with open(os.path.join(backup_dir, f"lucille_stump_museum_database_v2_{stamp}.json"), "w", encoding="utf-8") as bf:
                        json.dump(db_obj, bf, indent=2, ensure_ascii=False)
                for fld in ("back_notes", "ocr_text", "notes"):
                    if isinstance(p.get(fld), str) and p[fld].strip():
                        if action_mode == "Find & Replace Word/Name":
                            wrong_w, right_w = _split_find_replace_pair(replacement_text)
                            if wrong_w and right_w:
                                pat = re.compile(r"\b" + re.escape(wrong_w) + r"\b", re.IGNORECASE)
                                p[fld] = re.sub(r"\s{2,}", " ", pat.sub(right_w, p[fld])).strip()
                                db_changed = True
                        elif action_mode == "Replace Transcript / Summary Text" and replacement_text.strip():
                            p[fld] = replacement_text.strip()
                            db_changed = True
                        elif action_mode == "Remove Misread Word/Name" and replacement_text.strip():
                            pat = re.compile(r"\b" + re.escape(replacement_text.strip()) + r"\b", re.IGNORECASE)
                            p[fld] = re.sub(r"\s{2,}", " ", pat.sub("[illegible]", p[fld])).strip()
                            db_changed = True
                if action_mode == "Replace Transcript / Summary Text" and replacement_text.strip() and not db_changed:
                    if p.get("is_back_scan"):
                        p["back_notes"] = replacement_text.strip()
                    else:
                        p["ocr_text"] = replacement_text.strip()
                    db_changed = True
        if db_changed:
            with open(db_path, "w", encoding="utf-8") as f:
                json.dump(db_obj, f, indent=2, ensure_ascii=False)
            updated_files.append("lucille_stump_museum_database_v2.json")

    _sync_pb_json(ref_low,ref_stem_low,action_mode,replacement_text,updated_files)
    if updated_files:
        return True, f"Updated {', '.join(updated_files)}"
    return False, f"No matching transcript file found for '{ref_clean}'."

# -------------------------------------------------------------
# THEME & URL ROUTING (Preserves Page, Decade, Tab, and Theme)
# -------------------------------------------------------------
detail_id_from_url = None
page_from_url = None
if "active_detail_key" not in st.session_state:
    st.session_state.active_detail_key = None

if hasattr(st, "query_params"):
    if "theme" in st.query_params:
        st.session_state.theme_name = urllib.parse.unquote(st.query_params["theme"])
        del st.query_params["theme"]
    if "tab" in st.query_params:
        st.session_state.active_tab = st.query_params["tab"]
        del st.query_params["tab"]
    if "decade" in st.query_params:
        st.session_state.selected_decade = urllib.parse.unquote(st.query_params["decade"])
        del st.query_params["decade"]
    if "page" in st.query_params:
        try:
            page_from_url = int(st.query_params["page"])
        except ValueError:
            pass
        del st.query_params["page"]
    if "detail" in st.query_params:
        detail_id_from_url = st.query_params["detail"]
        st.session_state.active_detail_key = detail_id_from_url
        del st.query_params["detail"]
else:
    qp = st.experimental_get_query_params()
    if "theme" in qp:
        st.session_state.theme_name = urllib.parse.unquote(qp["theme"][0])
        del qp["theme"]
    if "tab" in qp:
        st.session_state.active_tab = qp["tab"][0]
        del qp["tab"]
    if "decade" in qp:
        st.session_state.selected_decade = urllib.parse.unquote(qp["decade"][0])
        del qp["decade"]
    if "page" in qp:
        try:
            page_from_url = int(qp["page"][0])
        except Exception:
            pass
        del qp["page"]
    if "detail" in qp:
        detail_id_from_url = qp["detail"][0]
        st.session_state.active_detail_key = detail_id_from_url
        del qp["detail"]
    try:
        st.experimental_set_query_params(**qp)
    except Exception:
        pass

if "theme_name" not in st.session_state:
    st.session_state.theme_name = "Midnight Dark"
if "active_tab" not in st.session_state:
    st.session_state.active_tab = "photos"
if "selected_decade" not in st.session_state or st.session_state.selected_decade not in DECADES:
    st.session_state.selected_decade = DECADES[0]
if "page_num" not in st.session_state:
    st.session_state.page_num = 1
if "docs_page_num" not in st.session_state:
    st.session_state.docs_page_num = 1
if "tape_page_num" not in st.session_state:
    st.session_state.tape_page_num = 1
if "enlarged_label" not in st.session_state:
    st.session_state.enlarged_label = None
if "global_search_input" not in st.session_state:
    st.session_state.global_search_input = ""
if st.session_state.get("search_category") not in ("all", "tapes", "docs", "photos"):
    st.session_state.search_category = "all"
if "active_audio_hit" not in st.session_state:
    st.session_state.active_audio_hit = None
if "search_detail_view" not in st.session_state:
    st.session_state.search_detail_view = None
if "search_enlarged_label" not in st.session_state:
    st.session_state.search_enlarged_label = None
if "show_tape_wizard" not in st.session_state:
    st.session_state.show_tape_wizard = False

if page_from_url is not None:
    if st.session_state.active_tab == "docs":
        st.session_state.docs_page_num = page_from_url
    else:
        st.session_state.page_num = page_from_url

def clear_detail_param():
    st.session_state.active_detail_key = None
    if hasattr(st, "query_params"):
        if "detail" in st.query_params:
            del st.query_params["detail"]
    else:
        qp = st.experimental_get_query_params()
        if "detail" in qp:
            del qp["detail"]
        try:
            st.experimental_set_query_params(**qp)
        except Exception:
            pass

def set_detail_param(new_key):
    st.session_state.active_detail_key = new_key
    if hasattr(st, "query_params"):
        st.query_params["detail"] = new_key
    else:
        qp = st.experimental_get_query_params()
        qp["detail"] = new_key
        st.experimental_set_query_params(**qp)

def update_theme():
    st.session_state.theme_name = st.session_state.get("theme_selector", st.session_state.get("theme_name", "Midnight Dark"))

theme_keys = list(THEMES.keys())
default_theme_index = theme_keys.index("Midnight Dark")
current_theme_index = theme_keys.index(st.session_state.theme_name) if st.session_state.theme_name in theme_keys else default_theme_index
st.session_state.setdefault("grid_cols_shared", 6)
theme = THEMES[st.session_state.theme_name]

# Apply Global CSS based on locked theme
st.markdown(f"""
    <style>
        .stApp {{ background-color: {theme['bg']}; color: {theme['text']}; }}
        section[data-testid="stSidebar"] {{ background-color: {theme['sidebar_bg']}; color: {theme['sidebar_text']}; }}
        section[data-testid="stSidebar"] .stMarkdown,
        section[data-testid="stSidebar"] label,
        section[data-testid="stSidebar"] .stCaption,
        section[data-testid="stSidebar"] p {{ color: {theme['sidebar_text']} !important; }}
        div.stButton > button, button[data-testid="stPopoverButton"], [data-testid="stPopover"] button {{
            color: {theme['text']}
 !important; background-color: {theme['card_bg']} !important;
            border: 1px solid {theme['border']} !important; font-weight: 600 !important;
        }}
        div.stButton > button[kind="primary"] {{ color: #ffffff !important; background-color: #ff4b4b !important; }}
        .search-card {{
            background-color: {theme['card_bg']};
            border: 1px solid {theme['border']};
            border-radius: 8px;
            padding: 12px 16px;
            margin-bottom: 10px;
        }}
        .search-badge {{
            display: inline-block;
            font-size: 0.78rem;
            font-weight: 700;
            padding: 2px 8px;
            border-radius: 999px;
            background-color: {theme['sidebar_bg']};
            border: 1px solid {theme['border']};
            margin-right: 8px;
        }}
        input[type="text"], textarea, [data-baseweb="input"] input, [data-baseweb="textarea"] textarea {{
            color: {theme['text']} !important;
            background-color: {theme['card_bg']} !important;
            caret-color: {theme['text']} !important;
        }}
        [data-baseweb="select"] > div, [data-baseweb="select"] span {{
            color: {theme['text']} !important;
            background-color: {theme['card_bg']} !important;
        }}
        input::placeholder, textarea::placeholder {{
            color: {theme['text']} !important;
            opacity: 0.65 !important;
        }}
        [data-testid="stExpander"] {{
            background-color: {theme['card_bg']} !important;
            border: 1px solid {theme['border']} !important;
            border-radius: 8px !important;
        }}
        [data-testid="stExpander"] details,
        [data-testid="stExpander"] summary,
        [data-testid="stExpander"] summary:hover,
        [data-testid="stExpander"] summary:focus,
        [data-testid="stExpander"] details[open] > summary,
        [data-testid="stExpander"] [data-testid="stExpanderDetails"] {{
            background-color: {theme['card_bg']} !important;
            color: {theme['text']} !important;
        }}
        [data-testid="stExpander"] summary p,
        [data-testid="stExpander"] summary span,
        [data-testid="stExpander"] summary svg {{
            color: {theme['text']} !important;
            fill: {theme['text']} !important;
        }}
    </style>
""", unsafe_allow_html=True)

def inject_keyboard_navigation(prev_match_text=None, next_match_text=None, escape_match_text=None):
    """Injects Left/Right arrow and Escape keyboard navigation onto window.parent.document
    that clicks matching non-disabled buttons while ignoring typing inside inputs/dropdowns."""
    prev_js = json.dumps(prev_match_text or "")
    next_js = json.dumps(next_match_text or "")
    esc_js = json.dumps(escape_match_text or "")
    components.html(
        f"""
        <script>
        (function() {{
            const pWin = window.parent || window;
            const pDoc = pWin.document;
            if (!pDoc) return;

            if (pWin._museumArrowHandler) {{
                pDoc.removeEventListener("keydown", pWin._museumArrowHandler, true);
            }}

            function normLabel(s) {{
                return (s || "").replace(/[\uFE0E\uFE0F]/g, "").replace(/\s+/g, " ").trim().toLowerCase();
            }}

            function findMatchingButton(matchStr) {{
                if (!matchStr) return null;
                const rawNeedle = normLabel(matchStr);
                const strippedNeedle = rawNeedle.replace(/^[^a-z0-9]+/i, "").trim();
                const needles = strippedNeedle && strippedNeedle !== rawNeedle ? [rawNeedle, strippedNeedle] : [rawNeedle];
                const roots = [pDoc.querySelector('[data-testid="stMain"]') || pDoc, pDoc];
                for (const root of roots) {{
                    const candidates = Array.from(root.querySelectorAll("button"));
                    for (const ndl of needles) {{
                        for (const btn of candidates) {{
                            if (btn.disabled) continue;
                            const label = normLabel(btn.innerText || btn.textContent || "");
                            if (label.includes(ndl)) return btn;
                        }}
                    }}
                }}
                return null;
            }}

            try {{ pWin.focus(); }} catch (err) {{}}

            pWin._museumArrowHandler = function(e) {{
                const active = pDoc.activeElement;
                const tag = active ? (active.tagName || "").toUpperCase() : "";
                if (
                    tag === "INPUT" ||
                    tag === "TEXTAREA" ||
                    tag === "SELECT" ||
                    (active && active.isContentEditable)
                ) {{
                    return;
                }}

                const prevText = {prev_js};
                const nextText = {next_js};
                const escText = {esc_js};

                if (e.key === "ArrowLeft" && prevText) {{
                    const prevBtn = findMatchingButton(prevText);
                    if (prevBtn) {{
                        e.preventDefault();
                        e.stopPropagation();
                        prevBtn.click();
                    }}
                }} else if (e.key === "ArrowRight" && nextText) {{
                    const nextBtn = findMatchingButton(nextText);
                    if (nextBtn) {{
                        e.preventDefault();
                        e.stopPropagation();
                        nextBtn.click();
                    }}
                }} else if (e.key === "Escape" && escText) {{
                    const backBtn = findMatchingButton(escText);
                    if (backBtn) {{
                        e.preventDefault();
                        e.stopPropagation();
                        backBtn.click();
                    }}
                }}
            }};

            pDoc.addEventListener("keydown", pWin._museumArrowHandler, true);
        }})();
        </script>
        """,
        height=0,
        width=0,
    )

_GDRIVE_CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".gdrive_cache")

def _resolve_gdrive_path(file_path):
    if not (isinstance(file_path, str) and file_path.startswith("gdrive://")):
        return file_path
    file_id = file_path.replace("gdrive://", "", 1).strip()
    if "#" in file_id:
        file_id = file_id.split("#", 1)[0].strip()
    os.makedirs(_GDRIVE_CACHE_DIR, exist_ok=True)
    cached_path = os.path.join(_GDRIVE_CACHE_DIR, file_id)
    if os.path.exists(cached_path) and os.path.getsize(cached_path) > 0:
        return cached_path
    if _has_secret("gcp_service_account"):
        import io
        from google.oauth2 import service_account
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaIoBaseDownload

        _creds = service_account.Credentials.from_service_account_info(
            dict(st.secrets["gcp_service_account"]),
            scopes=["https://www.googleapis.com/auth/drive.readonly"],
        )
        _drive = build("drive", "v3", credentials=_creds)
        _req = _drive.files().get_media(fileId=file_id)
        _buf = io.BytesIO()
        _dl = MediaIoBaseDownload(_buf, _req)
        _done = False
        while not _done:
            _, _done = _dl.next_chunk()
        with open(cached_path, "wb") as _f:
            _f.write(_buf.getvalue())
        return cached_path
    return file_path
def get_safe_display_image(file_path):
    try:
        file_path = _resolve_gdrive_path(file_path)
        img = Image.open(file_path)
        img = ImageOps.exif_transpose(img)
        if img.mode in ("I;16", "I;16L", "I;16B", "I", "F"):
            import numpy as np
            arr = np.array(img, dtype=np.float32)
            min_val, max_val = arr.min(), arr.max()
            if max_val > min_val:
                arr = (arr - min_val) / (max_val - min_val) * 255.0
            else:
                arr = np.zeros_like(arr)
            img = Image.fromarray(arr.astype(np.uint8)).convert("RGB")
        elif img.mode != "RGB":
            img = img.convert("RGB")
        img.thumbnail((2500, 2500), Image.Resampling.LANCZOS)
        return img
    except Exception:
        return file_path

@st.cache_data(show_spinner=False)
def get_fast_thumb_path(file_path):
    try:
        file_path = _resolve_gdrive_path(file_path)
        if isinstance(file_path, str) and os.path.exists(file_path):
            file_key = hashlib.md5(file_path.encode('utf-8')).hexdigest()
        else:
            return file_path

        thumb_cache_path = os.path.join(CACHE_DIR, f"thumb_v10_{file_key}.jpg")
        if os.path.exists(thumb_cache_path):
            return thumb_cache_path

        img = get_safe_display_image(file_path)
        if isinstance(img, str):
            img = Image.open(file_path)

        thumb = img.copy()
        thumb.thumbnail((400, 400), Image.Resampling.LANCZOS)
        thumb.save(thumb_cache_path, format="JPEG", quality=85)
        return thumb_cache_path
    except Exception:
        return file_path

@st.cache_data(show_spinner=False)
def get_fast_thumb_b64(path_or_bytes):
    try:
        thumb_path = get_fast_thumb_path(path_or_bytes)
        if thumb_path and os.path.exists(thumb_path):
            with open(thumb_path, "rb") as f:
                return base64.b64encode(f.read()).decode('utf-8')
        return None
    except Exception:
        return None

@st.cache_data
def scan_all_audio_files():
    audio_list = []
    tapes_dir = os.path.join(APP_DIR, "TAPES")
    seen_paths = set()
    for d in [tapes_dir, APP_DIR]:
        if os.path.exists(d):
            for root, dirs, files in os.walk(d):
                dirs[:] = [x for x in dirs if x.lower() not in {"removed_from_museum", "excluded_audio", "backups", ".cache"}]
                for f in files:
                    if f.lower().endswith(".mp3"):
                        abs_path = os.path.abspath(os.path.join(root, f))
                        norm_path = os.path.normcase(abs_path)
                        if norm_path not in seen_paths:
                            seen_paths.add(norm_path)
                            audio_list.append(abs_path)
    return audio_list

all_audio_files = scan_all_audio_files()
audio_path_by_name = {os.path.basename(p).lower(): p for p in all_audio_files}
if not all_audio_files and _has_secret("gcp_service_account"):
    @st.cache_data(ttl=600, show_spinner="Loading audio tape index from Google Drive...")
    def _scan_gdrive_audio_files(_root_folder_id):
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        _creds = service_account.Credentials.from_service_account_info(
            dict(st.secrets["gcp_service_account"]),
            scopes=["https://www.googleapis.com/auth/drive.readonly"],
        )
        _drive = build("drive", "v3", credentials=_creds)
        _audio_files = []

        def _walk_audio(folder_id):
            page_token = None
            while True:
                res = _drive.files().list(
                    q=f"'{folder_id}' in parents and trashed = false",
                    fields="nextPageToken, files(id, name, mimeType)",
                    pageSize=1000,
                    pageToken=page_token,
                ).execute()
                for item in res.get("files", []):
                    name = item.get("name", "")
                    if item.get("mimeType") == "application/vnd.google-apps.folder":
                        if name.lower() in {"removed_from_museum", "excluded_audio", "backups", "app_backups"}:
                            continue
                        _walk_audio(item["id"])
                    elif name.lower().endswith(".mp3"):
                        _audio_files.append(f"gdrive://{item['id']}#{name}")
                page_token = res.get("nextPageToken")
                if not page_token:
                    break

        _walk_audio(_root_folder_id)
        return _audio_files

    try:
        all_audio_files = _scan_gdrive_audio_files(st.secrets.get("GDRIVE_ROOT_FOLDER_ID", MUSEUM_FOLDER_ID))
        audio_path_by_name = {
            p.split("#", 1)[1].lower() if "#" in p else os.path.basename(p).lower(): p
            for p in all_audio_files
        }
    except Exception as _e:
        st.warning(f"Could not scan Google Drive audio files: {_e}")

@st.cache_data
def scan_all_label_files():
    label_list = []
    labels_dir = os.path.join(APP_DIR, "LABELS")
    seen_paths = set()
    for d in [labels_dir, APP_DIR]:
        if os.path.exists(d):
            for root, dirs, files in os.walk(d):
                dirs[:] = [x for x in dirs if x.lower() not in {"removed_from_museum", "excluded_audio", "backups", ".cache"}]
                for f in files:
                    if f.lower().endswith((".tif", ".tiff", ".jpg", ".jpeg", ".png")):
                        if "g stump" in f.lower().replace("-", " "):
                            abs_path = os.path.abspath(os.path.join(root, f))
                            norm_path = os.path.normcase(abs_path)
                            if norm_path not in seen_paths:
                                seen_paths.add(norm_path)
                                label_list.append(abs_path)
    return label_list

all_label_files = scan_all_label_files()

if not all_label_files and _has_secret("gcp_service_account"):
    @st.cache_data(ttl=600, show_spinner="Loading cassette labels from Google Drive...")
    def _scan_gdrive_label_files(_root_folder_id):
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        _creds = service_account.Credentials.from_service_account_info(
            dict(st.secrets["gcp_service_account"]),
            scopes=["https://www.googleapis.com/auth/drive.readonly"],
        )
        _drive = build("drive", "v3", credentials=_creds)
        _label_files = []

        def _walk_labels(folder_id):
            page_token = None
            while True:
                res = _drive.files().list(
                    q=f"'{folder_id}' in parents and trashed = false",
                    fields="nextPageToken, files(id, name, mimeType)",
                    pageSize=1000,
                    pageToken=page_token,
                ).execute()
                for item in res.get("files", []):
                    name = item.get("name", "")
                    if item.get("mimeType") == "application/vnd.google-apps.folder":
                        if name.lower() in {"removed_from_museum", "excluded_audio", "backups", "app_backups"}:
                            continue
                        _walk_labels(item["id"])
                    elif name.lower().endswith((".tif", ".tiff", ".jpg", ".jpeg", ".png")):
                        if ("g stump" in name.lower().replace("_", " ").replace("-", " ") or "cassette" in name.lower()) and ("label" in name.lower() or re.search(r"\d+", name)):
                            _label_files.append(f"gdrive://{item['id']}#{name}")
                page_token = res.get("nextPageToken")
                if not page_token:
                    break

        _walk_labels(_root_folder_id)
        return _label_files

    try:
        all_label_files = _scan_gdrive_label_files(st.secrets.get("GDRIVE_ROOT_FOLDER_ID", MUSEUM_FOLDER_ID))
    except Exception as _e:
        st.warning(f"Could not scan Google Drive label files: {_e}")

def _matches_tape_label_number(filename: str, tape_num: int) -> bool:
    """Match cassette/tape label filenames to a single tape_num (e.g., G Stump Tapes003.jpg, G Stump Tapes094a.jpg)."""
    name = (filename or "").lower().replace("_", " ").replace("-", " ")
    if any(bad in name for bad in ("1930s", "1940s", "1950s", "1960s", "1970s", "1980s", "portrait", "letter")):
        return False
    m = re.search(r'(?:tapes?|label|cassette)\s*0*(\d+)([a-z])?(?=\D|$)', name)
    if not m:
        return False
    return int(m.group(1)) == int(tape_num)


def get_grouped_tape_media(tape_num):
    num_str_3 = f"{tape_num:03d}"
    matched_audio = []
    seen_audio_filenames = set()

    for a_path in all_audio_files:
        fn_low = (a_path.split("#", 1)[1] if "#" in a_path else os.path.basename(a_path)).lower()
        canon_a = re.sub(r"stump\s*0*(\d+)", lambda m: f"stump{int(m.group(1)):03d}", fn_low)
        if canon_a in seen_audio_filenames:
            continue
        if "grandmastumphistory" in fn_low:
            if tape_num == 18:
                seen_audio_filenames.add(canon_a)
                matched_audio.append({"label": "Grandma Stump Oral Family History (90-min)", "path": a_path})
            continue

        if re.search(rf'^stump\s*0*{tape_num}[a-ca-c]?(\.mp3|\b)', fn_low):
            seen_audio_filenames.add(canon_a)
            matched_audio.append({"label": f"Tape {num_str_3}", "path": a_path})

    matched_audio.sort(key=lambda x: x["path"].lower())
    matched_labels = []
    seen_label_sources = set()

    for l_path in all_label_files:
        _l_raw = l_path.split("#", 1)[1] if "#" in l_path else os.path.basename(l_path)
        if not _matches_tape_label_number(_l_raw, tape_num):
            continue
        if l_path not in seen_label_sources:
            seen_label_sources.add(l_path)
            matched_labels.append({"source": l_path, "name": _l_raw})

    matched_labels.sort(key=lambda x: x["name"].lower())
    return matched_audio, matched_labels

def natural_sort_key(s):
    return [int(text) if text.isdigit() else text.lower() for text in re.split(r'(\d+)', os.path.basename(s))]


@st.cache_data(show_spinner=False)
def scan_all_video_files():
    """Return sorted list of video file paths inside C:\stump_family_museum\Videos."""
    vdir = os.path.join(APP_DIR, "Videos")
    os.makedirs(vdir, exist_ok=True)
    valid_exts = (".mp4", ".mov", ".m4v", ".webm")
    found = []
    for root, dirs, files in os.walk(vdir):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for fname in files:
            if fname.lower().endswith(valid_exts):
                found.append(os.path.abspath(os.path.join(root, fname)))
    found.sort(key=natural_sort_key)
    return found

def assign_decade_from_folder(subfolder_name):
    sf_low = subfolder_name.lower()
    if "30" in sf_low or "birth" in sf_low:
        return "Birth – 1930s"
    elif "40" in sf_low:
        return "1940s"
    elif "50" in sf_low:
        return "1950s"
    elif "60" in sf_low:
        return "1960s"
    elif "70" in sf_low:
        return "1970s"
    elif "80" in sf_low:
        return "1980s & Later"
    else:
        return "Uncategorized"

@st.cache_data
def scan_photo_files_live():
    photos = []
    photos_dir = os.path.join(APP_DIR, "photos")
    if not os.path.exists(photos_dir):
        photos_dir = APP_DIR
    valid_exts = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff")
    ignore_dirs = {
        ".venv", "scratch", "labels", "tapes", "backups", ".git", ".cache",
        "transcripts", "document_transcripts", "tape_verification_cache", "faster-whisper-xxl", "removed_from_museum"
    }
    seen_paths = set()

    if os.path.exists(photos_dir):
        for root, dirs, files in os.walk(photos_dir):
            dirs[:] = [d for d in dirs if d.lower() not in ignore_dirs and not d.startswith(".")]
            rel_folder = os.path.relpath(root, photos_dir)
            for f in files:
                if f.lower().endswith(valid_exts):
                    abs_path = os.path.abspath(os.path.join(root, f))
                    norm_path = os.path.normcase(abs_path)
                    if norm_path not in seen_paths:
                        seen_paths.add(norm_path)
                        sub_f = rel_folder if rel_folder != "." else "Main Photos Folder"
                        photos.append({
                            "file_name": f, "full_path": abs_path,
                            "subfolder": sub_f, "decade": assign_decade_from_folder(sub_f)
                        })
    photos.sort(key=lambda x: natural_sort_key(x["file_name"]))
    return photos

all_photos = scan_photo_files_live()
if not all_photos and _has_secret("gcp_service_account"):
    @st.cache_data(ttl=600, show_spinner="Loading museum photo index from Google Drive...")
    def _scan_gdrive_photos(_root_folder_id="1SvlgkvBHba5llIeJ8eLmbJOLbE40_Gp5"):
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        _creds = service_account.Credentials.from_service_account_info(
            dict(st.secrets["gcp_service_account"]),
            scopes=["https://www.googleapis.com/auth/drive.readonly"],
        )
        _drive = build("drive", "v3", credentials=_creds)
        _valid_exts = (".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".bmp")
        _photos = []

        def _walk_folder(folder_id, rel_path=""):
            page_token = None
            while True:
                res = _drive.files().list(
                    q=f"'{folder_id}' in parents and trashed = false",
                    fields="nextPageToken, files(id, name, mimeType)",
                    pageSize=1000,
                    pageToken=page_token,
                ).execute()
                for item in res.get("files", []):
                    name = item.get("name", "")
                    if item.get("mimeType") == "application/vnd.google-apps.folder":
                        if name.lower() in ("app_backups", "backups", "photo_back_transcripts", "excluded_audio"):
                            continue
                        sub_rel = f"{rel_path}/{name}".strip("/")
                        _walk_folder(item["id"], sub_rel)
                    elif name.lower().endswith(_valid_exts):
                        sub_f = rel_path if rel_path else "Main Photos Folder"
                        _photos.append({
                            "file_name": name,
                            "full_path": f"gdrive://{item['id']}",
                            "drive_id": item["id"],
                            "subfolder": sub_f,
                            "decade": assign_decade_from_folder(sub_f),
                        })
                page_token = res.get("nextPageToken")
                if not page_token:
                    break

        _walk_folder(_root_folder_id)
        _photos.sort(key=lambda x: natural_sort_key(x["file_name"]))
        return _photos

    try:
        all_photos = _scan_gdrive_photos(
            st.secrets.get("GDRIVE_ROOT_FOLDER_ID", "1SvlgkvBHba5llIeJ8eLmbJOLbE40_Gp5")
        )
    except Exception as _e:
        st.error(f"Could not scan Google Drive photos: {_e}")

classified_photos = [p for p in all_photos if p.get("decade") != "Uncategorized"]
doc_photos = [p for p in all_photos if p.get("decade") == "Uncategorized"]

photo_ocr_lookup = {}
for p_record in db.get("photo_catalog", []):
    fn = p_record.get("file_name", "").strip().lower()
    ocr_txt = p_record.get("ocr_text", "")
    back_notes = p_record.get("back_notes", "")
    combined_text = f"{ocr_txt} {back_notes}".lower()
    photo_ocr_lookup[fn] = combined_text

def build_grouped_records(photo_list, filter_decade=None, query=""):
    grouped_records = {}
    all_groups_lookup = {}

    for rec in photo_list:
        base = os.path.splitext(rec.get("file_name", ""))[0].strip()
        match = re.search(r'^(.*?)(\d{3,})\s*([a-zA-Z]*)$', base)
        if match:
            prefix = re.sub(r'[^a-z0-9]', '', match.group(1).lower())
            number = match.group(2)
            suffix = match.group(3).lower() if match.group(3) else ''
            key = (prefix, number)
        else:
            suffix = ''
            key = (base.lower(), '')

        if key not in grouped_records:
            grouped_records[key] = {"primary": None, "suffixes": {}}
        if suffix:
            grouped_records[key]["suffixes"][suffix] = rec
        else:
            if grouped_records[key]["primary"] is None:
                grouped_records[key]["primary"] = rec
            else:
                grouped_records[key]["suffixes"][base.lower()] = rec

    filtered_groups = []
    for key, group in grouped_records.items():
        if not group["primary"] and group["suffixes"]:
            first_key = sorted(group["suffixes"].keys())[0]
            group["primary"] = group["suffixes"].pop(first_key)

        if not group["primary"]:
            continue

        safe_key = hashlib.md5(group["primary"]['full_path'].encode('utf-8')).hexdigest()
        all_groups_lookup[safe_key] = group

        if filter_decade and filter_decade != group["primary"].get("decade", "") and not query:
            continue

        all_recs = [group["primary"]] + list(group["suffixes"].values())

        if query:
            match_found = False
            for r in all_recs:
                f_name_lower = r.get("file_name", "").lower()
                if query in f_name_lower:
                    match_found = True
                    break
                if query in r.get("subfolder", "").lower():
                    match_found = True
                    break
                if query in photo_ocr_lookup.get(f_name_lower, ""):
                    match_found = True
                    break
                if query in doc_transcript_lookup.get(f_name_lower, "").lower():
                    match_found = True
                    break
            if not match_found:
                continue

        filtered_groups.append(group)

    return filtered_groups, all_groups_lookup

def build_filename_to_detail_target():
    """Map every photo/doc filename (including a/b/c backs) to its detail view target."""
    target_map = {}
    for tab_name, plist in (("photos", classified_photos), ("docs", doc_photos)):
        _, lookup = build_grouped_records(plist, filter_decade=None, query="")
        for safe_key, grp in lookup.items():
            primary = grp["primary"]
            target = {
                "tab": tab_name,
                "detail_key": safe_key,
                "decade": primary.get("decade", DECADES[0]),
                "primary_path": primary["full_path"],
                "primary_name": primary["file_name"],
                "group": grp,
            }
            target_map[primary["file_name"].lower()] = dict(target, is_back_scan=False, matched_path=primary["full_path"], suffix_label="")
            for s_key, s_rec in grp["suffixes"].items():
                target_map[s_rec["file_name"].lower()] = dict(
                    target,
                    is_back_scan=True,
                    matched_path=s_rec["full_path"],
                    suffix_label=s_key.upper(),
                )
    docs_dir = os.path.join(APP_DIR, "document_transcripts")
    if os.path.isdir(docs_dir):
        for _jf in os.listdir(docs_dir):
            if not _jf.lower().endswith(".json"):
                continue
            try:
                with open(os.path.join(docs_dir, _jf), "r", encoding="utf-8") as _f:
                    _rec = json.load(_f)
                _fn = str(_rec.get("file_name") or "").strip()
                if _fn and _fn.lower() not in target_map:
                    _rel = str(_rec.get("relative_path") or "").strip()
                    _full = os.path.abspath(os.path.join(APP_DIR, _rel)) if _rel else ""
                    _dec = assign_decade_from_folder(str(_rec.get("folder") or _rel))
                    _is_photo = (_dec != "Uncategorized")
                    _m_suf = re.search(r"\d([a-zA-Z]+)$", os.path.splitext(_fn)[0].strip())
                    _suf = _m_suf.group(1).upper() if _m_suf else ""
                    if _full and os.path.exists(_full):
                        target_map[_fn.lower()] = {
                            "tab": "photos" if _is_photo else "docs",
                            "detail_key": hashlib.md5(_full.encode("utf-8")).hexdigest(),
                            "decade": _dec if _is_photo else DECADES[0],
                            "primary_path": _full,
                            "primary_name": _fn,
                            "matched_path": _full,
                            "is_back_scan": bool(_suf),
                            "suffix_label": _suf,
                            "group": {"primary": {"file_name": _fn, "full_path": _full, "subfolder": str(_rec.get("folder") or ""), "decade": _dec}, "suffixes": {}},
                        }
            except Exception:
                continue
    return target_map

filename_to_detail_target = build_filename_to_detail_target()

def build_decade_groups_map(photo_list):
    """Returns a dict mapping each decade to its grouped photo list."""
    decade_map = {}
    for dec in DECADES:
        grps, _ = build_grouped_records(photo_list, filter_decade=dec, query="")
        decade_map[dec] = grps
    return decade_map

def get_adjacent_decades(current_decade, decade_map):
    """Finds the previous and next non-empty decades relative to current_decade."""
    if current_decade not in DECADES:
        return None, None
    idx = DECADES.index(current_decade)
    prev_dec = None
    for i in range(idx - 1, -1, -1):
        if decade_map.get(DECADES[i]):
            prev_dec = DECADES[i]
            break
    next_dec = None
    for i in range(idx + 1, len(DECADES)):
        if decade_map.get(DECADES[i]):
            next_dec = DECADES[i]
            break
    return prev_dec, next_dec

def _invalidate_ai_caches_for_target(target_ref, related_items=None):
    qa_p = Path(APP_DIR) / "archivist_qa_cache.json"
    if qa_p.is_file():
        try: qa_p.unlink()
        except Exception: pass
    clues_p = Path(APP_DIR) / "photo_ai_clues.json"
    if clues_p.is_file():
        try:
            import json as _j
            cobj = _j.loads(clues_p.read_text(encoding="utf-8"))
            if isinstance(cobj, dict):
                names = {str(target_ref or "").strip().lower(), str(Path(str(target_ref or "").strip()).with_suffix("")).lower()}
                for r in (related_items or []):
                    fn = str(r.get("file_name") or "").strip().lower()
                    if fn:
                        names.add(fn)
                        names.add(str(Path(fn).with_suffix("")).lower())
                chg = False
                for k in list(cobj.keys()):
                    kl = str(k).lower()
                    if kl in names or str(Path(kl).with_suffix("")).lower() in names:
                        cobj.pop(k, None); chg = True
                if chg: clues_p.write_text(_j.dumps(cobj, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception: pass


def _build_post_save_checkin(target_ref, old_text, new_text, wrong_w="", right_w=""):
    old_t, new_t = (old_text or "").strip(), (new_text or "").strip()
    low = f"{old_t} {new_t} {wrong_w} {right_w}".lower()
    sug = "Mazie Nichols was not a Robey; Pearl (Robey) later became Pearl Stump." if ("mazie" in low and "nichols" in low and ("robey" in low or "pearl" in low)) else (f"In museum records, {wrong_w} should read {right_w} (context: {target_ref})." if (wrong_w and right_w and wrong_w.lower() != right_w.lower()) else (f"Corrected text for {target_ref}: {new_t[:220]}" if (old_t and new_t and old_t != new_t) else ""))
    return {"target_ref": target_ref, "suggested_fact": sug, "related_cards": []}


def trigger_sidebar_correction(target_label: str, existing_text: str = ""):
    lbl = (target_label or "").strip()
    if lbl:
        st.session_state["_pending_corr_target"] = lbl
        st.session_state["_last_synced_corr_hint"] = lbl
        st.session_state["last_viewed_archive_item"] = lbl
    st.session_state["corr_prefill_full_text"] = str(existing_text or "")
    st.session_state["_pending_corr_full_text"] = str(existing_text or "")
    st.session_state["corr_expander_open"] = True; st.session_state["_pending_corr_scope"] = "One-Off"


def send_visitor_note_email(tgt,who,note):
    try:
        import smtplib; from email.message import EmailMessage
        u=str(st.secrets.get("GMAIL_USER","")).strip(); pw=str(st.secrets.get("GMAIL_APP_PASSWORD","")).strip(); to=str(st.secrets.get("NOTIFY_EMAIL",u)).strip()
        if not (u and pw and to): return False
        m=EmailMessage(); m["Subject"]="Pearl Stump Museum Note: "+str(tgt); m["From"]=u; m["To"]=to; m.set_content("Item: "+str(tgt)+chr(10)+"From: "+str(who)+chr(10)+chr(10)+str(note))
        with smtplib.SMTP_SSL("smtp.gmail.com",465,timeout=10) as c: c.login(u,pw); c.send_message(m)
        return True
    except Exception: return False

def render_inline_transcript_editor(target_file_name,current_text,key_prefix,related_names=None):
    t=(target_file_name or "").strip()
    if not t: return
    with st.expander("Leave a Note for the Archivist",expanded=False):
        st.caption("Know more or spot a correction? Leave a note for others; the Archivist will review.")
        w=st.text_input("Your name (optional):",key=f"{key_prefix}_w"); n=st.text_area("Note or correction:",key=f"{key_prefix}_n")
        if st.button("Submit Note",key=f"{key_prefix}_b") and n.strip(): es=load_corrections_log(); es.append(dict(id=t[:8],submitted_at="2026-12-15",submitted_by=w.strip() or "Family Visitor",target=t,action="Note Only (No Text Change)",problem=n.strip(),replacement_text=str(current_text or ""),status="pending")); save_corrections_log(es); send_visitor_note_email(t,w.strip() or "Family Visitor",n.strip()); st.success("Thank you! Your note has been sent."); st.rerun()

from photo_detective_v905 import render_photo_detective_panel
from museum_archivist_v906 import render_ask_archivist_panel


def render_group_detail_columns(group, item_label="Photo"):
    def _hl_ocr(h):
        raw=list(st.session_state.get('archivist_highlight_terms') or [])+list((st.session_state.get('archivist_last_result') or {}).get('terms') or [])
        ts=list(dict.fromkeys(t.strip() for t in raw if isinstance(t,str) and len(t.strip())>=2))
        if not ts: return h
        rx=re.compile(chr(92)+'b('+chr(124).join(re.escape(t) for t in ts)+r')\w*'+chr(92)+'b',re.I)
        return rx.sub(lambda m:chr(60)+'mark style='+chr(34)+'background:#facc15;color:#111827;padding:0 3px;border-radius:3px;font-weight:600;'+chr(34)+chr(62)+m.group(0)+chr(60)+'/mark'+chr(62),h)
    def _hl_hits(tx):
        raw=list(st.session_state.get('archivist_highlight_terms') or [])+list((st.session_state.get('archivist_last_result') or {}).get('terms') or [])
        ts=list(dict.fromkeys(t.strip() for t in raw if isinstance(t,str) and len(t.strip())>=2))
        return len(re.findall(chr(92)+'b('+chr(124).join(re.escape(t) for t in ts)+r')\w*'+chr(92)+'b',tx or '',re.I)) if ts else 0
    st.markdown(
        """
        <style>
        div[data-testid="stImage"] img {
            max-height: 500px;
            width: auto;
            max-width: 100%;
            object-fit: contain;
            margin: 0 auto;
        }
        div[data-testid="stExpander"],
        div[data-testid="stExpander"] details,
        div[data-testid="stExpander"] [data-testid="stExpanderDetails"],
        div[data-testid="stExpander"] [data-testid="stVerticalBlock"],
        div[data-testid="stExpander"] [data-testid="stMarkdownContainer"] {
            width: 100% !important;
            max-width: 100% !important;
        }
                div[data-testid="stRadio"] label,
        div[data-testid="stRadio"] label *,
        div[data-testid="stRadio"] p,
        div[data-testid="stRadio"] span {
            color: #f3f4f6 !important;
            opacity: 1 !important;
        }
        div[data-testid="stRadio"] label strong {
            color: #facc15 !important;
        }
        .museum-transcript-box {
            display: block !important;
            width: 100% !important;
            max-width: 100% !important;
            box-sizing: border-box !important;
            padding: 16px 20px;
            border-radius: 8px;
            border: 1px solid rgba(148, 163, 184, 0.35);
            background: rgba(15, 23, 42, 0.35);
            font-size: 1.05rem;
            line-height: 1.7;
            white-space: pre-wrap !important;
            overflow-wrap: break-word !important;
            word-break: normal !important;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )
    st.markdown(chr(60)+'style'+chr(62)+chr(46)+'museum-transcript-box mark'+chr(123)+'background:#facc15;color:#111827;padding:0 3px;border-radius:3px;font-weight:700;'+chr(125)+chr(60)+'/style'+chr(62),unsafe_allow_html=True)
    p, s = group["primary"], sorted(group["suffixes"].items())
    pf = p["file_name"]
    st.markdown("<div id=stump-match-box></div>", unsafe_allow_html=True)
    components.html("<script>function go(){var d=parent.document,e=d.querySelector('.museum-transcript-box mark')||d.getElementById('stump-match-box');if(e)e.scrollIntoView({behavior:'smooth',block:'center'});}setTimeout(go,300);setTimeout(go,800);</script><!--"+str(time.time())+"-->",height=0)



    tc = st.columns([1.0] + [1.0] * min(2, len(s))) if s else [st.container()]
    with tc[0]:
        st.markdown(f"##### 🖼️ Front {item_label} Master Scan")
        st.image(get_safe_display_image(p["full_path"]), caption=f"Front: {pf}", use_container_width=True)
    for i, (k, r) in enumerate(s):
        tc[1 + (i % (len(tc) - 1))].markdown(f"##### 🏷️ Reverse Side ({k.upper()})")
        tc[1 + (i % (len(tc) - 1))].image(get_safe_display_image(r["full_path"]), caption=r["file_name"], use_container_width=True)
    if not s:
        st.caption("No corresponding A/B/C handwritten back scans found for this item number.")
    st.markdown("---")
    st.markdown(f"### 📋 `{pf}`")
    if p.get("subfolder"):
        st.caption(f"Folder: `{p['subfolder']}`")
    bf = pf.lower()
    ft = doc_transcript_lookup.get(bf, "")
    stx = [(k.upper(), r["file_name"], doc_transcript_lookup.get(r["file_name"].lower(), "")) for k, r in s if doc_transcript_lookup.get(r["file_name"].lower(), "")]
    if not (ft or stx) and bf in photo_ocr_lookup and photo_ocr_lookup[bf].strip():
        with st.expander("📝 Show Transcribed Back Notes (OCR)", expanded=True):
            st.markdown(f"<div id='stump-match-box' class='museum-transcript-box'>{_hl_ocr(html.escape(photo_ocr_lookup[bf]))}</div>", unsafe_allow_html=True)
    if ft or stx:
        with st.expander("✍️ Transcribed Handwriting / Document Text", expanded=True):
            _tx_pages = []
            if ft and ft.strip():
                _tx_pages.append((f"Front ({pf})", pf, ft, f"inl_front_{pf}"))
            for lb, fn, tx in stx:
                if tx and tx.strip():
                    _tx_pages.append((f"Page {lb} ({fn})", fn, tx, f"inl_suf_{fn}"))
            if _tx_pages:
                _pg_hits=[_hl_hits(x[2]) for x in _tx_pages]
                _pg_opts=[x[0]+(f' :orange[**[{h} match'+('es]' if h!=1 else ']')+'**]' if h else '') for x,h in zip(_tx_pages,_pg_hits)]
                _first_m=next((ix for ix,h in enumerate(_pg_hits) if h),0)
                _sel_opt=st.radio('Select page text to read:',_pg_opts,index=_first_m,horizontal=True,key=f'tx_page_sel_{pf}') if len(_pg_opts)!=1 else _pg_opts[0]
                _sel_idx=_pg_opts.index(_sel_opt) if _sel_opt in _pg_opts else 0
                _sel_lbl=_tx_pages[_sel_idx][0]
                _m_idxs=[ix for ix,h in enumerate(_pg_hits) if h]
                if len(_m_idxs)>=2:
                    _nxt=next((ix for ix in _m_idxs if ix!=_sel_idx and ix==_m_idxs[(_m_idxs.index(_sel_idx)+1)%len(_m_idxs)]) if _sel_idx in _m_idxs else (ix for ix in _m_idxs),_m_idxs[0])
                    if st.button(f'Next Match Page -> {_tx_pages[_nxt][0]}',key=f'nxt_m_{pf}'): st.session_state[f'tx_page_sel_{pf}']=_pg_opts[_nxt]; st.rerun()
                for _plbl, _pfn, _ptx, _pk in _tx_pages:
                    if _plbl == _sel_lbl:
                        _nl = chr(10)
                        _norm_tx = _ptx.replace(chr(13) + _nl, _nl).replace(chr(13), _nl)
                        _paras = [blk.strip().replace(chr(96), "") for blk in _norm_tx.split(_nl + _nl) if blk.strip()]
                        _clean_tx = (_nl + _nl).join(" ".join(ln.strip() for ln in pr.splitlines() if ln.strip()) for pr in _paras)
                        _safe_tx_html = _hl_ocr(html.escape(_clean_tx))
                        st.markdown("<style>div[data-testid=stRadio] label p{font-weight:500 !important;}</style>", unsafe_allow_html=True)
                        st.markdown(f"**{_plbl}**")
                        st.markdown(f"<div id='stump-match-box' class='museum-transcript-box'>{_safe_tx_html}</div>", unsafe_allow_html=True)
    render_inline_transcript_editor(pf,ft or photo_ocr_lookup.get(bf,""),f"item_{pf}")


def render_gallery_or_detail(
    filtered_groups,
    all_groups_lookup,
    page_state_key,
    back_button_label,
    empty_msg,
    show_decades=False,
    item_label="Photo",
    decade_groups_map=None
):
    pg_size = 36
    cross_decade_enabled = bool(show_decades and not search_query and decade_groups_map)
    prev_decade, next_decade = (
        get_adjacent_decades(st.session_state.selected_decade, decade_groups_map)
        if cross_decade_enabled
        else (None, None)
    )

    active_detail_key = detail_id_from_url or st.session_state.get("active_detail_key")
    if active_detail_key and active_detail_key not in all_groups_lookup:
        active_detail_key = None
        st.session_state.active_detail_key = None
    if active_detail_key:
        inject_keyboard_navigation(
            prev_match_text=f"Previous {item_label}",
            next_match_text=f"Next {item_label}",
            escape_match_text=back_button_label,
        )

        current_idx = 0
        for i, grp in enumerate(filtered_groups):
            safe_key = hashlib.md5(grp['primary']['full_path'].encode('utf-8')).hexdigest()
            if safe_key == active_detail_key:
                current_idx = i
                break

        prev_key = None
        next_key = None
        prev_target_decade = None
        next_target_decade = None

        if current_idx > 0:
            prev_key = hashlib.md5(filtered_groups[current_idx - 1]['primary']['full_path'].encode('utf-8')).hexdigest()
        elif cross_decade_enabled and prev_decade:
            prev_dec_grps = decade_groups_map.get(prev_decade, [])
            if prev_dec_grps:
                prev_key = hashlib.md5(prev_dec_grps[-1]['primary']['full_path'].encode('utf-8')).hexdigest()
                prev_target_decade = prev_decade

        if current_idx < len(filtered_groups) - 1:
            next_key = hashlib.md5(filtered_groups[current_idx + 1]['primary']['full_path'].encode('utf-8')).hexdigest()
        elif cross_decade_enabled and next_decade:
            next_dec_grps = decade_groups_map.get(next_decade, [])
            if next_dec_grps:
                next_key = hashlib.md5(next_dec_grps[0]['primary']['full_path'].encode('utf-8')).hexdigest()
                next_target_decade = next_decade

        nav_col1, nav_col2, nav_col3 = st.columns([1, 2, 1])
        with nav_col1:
            if prev_key:
                prev_btn_label = f"⬅️ Previous {item_label} ({prev_target_decade})" if prev_target_decade else f"⬅️ Previous {item_label}"
                if st.button(prev_btn_label, use_container_width=True):
                    if prev_target_decade:
                        st.session_state.selected_decade = prev_target_decade
                        prev_total_pgs = max(1, (len(decade_groups_map[prev_target_decade]) + pg_size - 1) // pg_size)
                        st.session_state[page_state_key] = prev_total_pgs
                    else:
                        st.session_state[page_state_key] = ((current_idx - 1) // pg_size) + 1
                    set_detail_param(prev_key)
                    st.rerun()
        with nav_col2:
            if st.button(back_button_label, use_container_width=True):
                clear_detail_param()
                st.rerun()
        with nav_col3:
            if next_key:
                next_btn_label = f"Next {item_label} ({next_target_decade}) ➡️" if next_target_decade else f"Next {item_label} ➡️"
                if st.button(next_btn_label, use_container_width=True):
                    if next_target_decade:
                        st.session_state.selected_decade = next_target_decade
                        st.session_state[page_state_key] = 1
                    else:
                        st.session_state[page_state_key] = ((current_idx + 1) // pg_size) + 1
                    set_detail_param(next_key)
                    st.rerun()

        st.markdown("---")
        group = all_groups_lookup[active_detail_key]
        render_group_detail_columns(group, item_label=item_label)
        render_photo_detective_panel(
            group, db, doc_transcript_lookup, photo_ocr_lookup,
            SEARCH_DB_PATH, APP_DIR, format_mmss,
            get_safe_display_image, item_label=item_label,
        )
        if False:
            st.caption(
                "Moves the original scan file(s) (TIF/JPG/PNG) and transcript notes into Removed_From_Museum "
                "in their native formats so you can put them back anytime or use them in another museum."
            )
            mv_reason = st.text_input(
                "Plain-English reason (optional):",
                placeholder="e.g., Accidental scan, or belongs in another collection",
                key=f"mv_scan_reason_{active_detail_key}",
            )
            mv_confirm = st.checkbox(
                f"Yes, move this {item_label.lower()} out of the active museum",
                key=f"mv_scan_chk_{active_detail_key}",
            )
            if st.button(
                f"📦 Move {item_label} Out of Museum",
                disabled=not mv_confirm,
                key=f"mv_scan_btn_{active_detail_key}",
            ):
                ok_mv, msg_mv = move_scan_group_out_of_museum(group, item_label=item_label, reason_note=mv_reason)
                st.cache_data.clear()
                clear_detail_param()
                st.toast(msg_mv)
                st.rerun()
        st.markdown("---")

    else:
        grid_cols = int(st.session_state.get("grid_cols_shared", 6))
        jump_key = f"jump_{page_state_key}"

        if show_decades:
            if not search_query:
                d_cols = st.columns(len(DECADES))
                for i, dec in enumerate(DECADES):
                    if d_cols[i].button(dec, use_container_width=True, type="primary" if st.session_state.selected_decade == dec else "secondary"):
                        st.session_state.selected_decade = dec
                        st.session_state[page_state_key] = 1
                        st.session_state[jump_key] = 1
                        st.rerun()

        total_pgs = max(1, (len(filtered_groups) + pg_size - 1) // pg_size)

        if st.session_state[page_state_key] > total_pgs or st.session_state[page_state_key] < 1:
            st.session_state[page_state_key] = 1

        st.session_state[jump_key] = st.session_state[page_state_key]

        def go_prev_page(p_key=page_state_key, j_key=jump_key, prev_dec=prev_decade, dec_map=decade_groups_map):
            if st.session_state[p_key] > 1:
                st.session_state[p_key] -= 1
                st.session_state[j_key] = st.session_state[p_key]
            elif prev_dec and dec_map:
                st.session_state.selected_decade = prev_dec
                prev_total = max(1, (len(dec_map[prev_dec]) + pg_size - 1) // pg_size)
                st.session_state[p_key] = prev_total
                st.session_state[j_key] = prev_total

        def go_next_page(p_key=page_state_key, j_key=jump_key, max_p=total_pgs, next_dec=next_decade):
            if st.session_state[p_key] < max_p:
                st.session_state[p_key] += 1
                st.session_state[j_key] = st.session_state[p_key]
            elif next_dec:
                st.session_state.selected_decade = next_dec
                st.session_state[p_key] = 1
                st.session_state[j_key] = 1

        def on_jump_change(p_key=page_state_key, j_key=jump_key):
            st.session_state[p_key] = st.session_state.get(j_key, st.session_state.get(p_key, 1))

        if filtered_groups:
            inject_keyboard_navigation(prev_match_text="Previous", next_match_text="Next")

            current_pg = st.session_state[page_state_key]
            can_go_prev = (current_pg > 1) or bool(cross_decade_enabled and prev_decade)
            can_go_next = (current_pg < total_pgs) or bool(cross_decade_enabled and next_decade)

            prev_label = f"⬅️ Previous ({prev_decade})" if (current_pg <= 1 and cross_decade_enabled and prev_decade) else "⬅️ Previous"
            next_label = f"Next ({next_decade}) ➡️" if (current_pg >= total_pgs and cross_decade_enabled and next_decade) else "Next ➡️"

            c_prev, c_txt, c_next = st.columns([1, 2, 1])
            c_prev.button(
                prev_label,
                use_container_width=True,
                disabled=not can_go_prev,
                key=f"prev_{page_state_key}",
                on_click=go_prev_page,
            )

            with c_txt:
                col1, col2 = st.columns([1.5, 1])
                col1.markdown(
                    f"<div style='text-align:right; font-weight:bold; margin-top:8px;'>Page {current_pg} of {total_pgs} &nbsp;|&nbsp; Jump:</div>",
                    unsafe_allow_html=True
                )
                col2.selectbox(
                    "Jump",
                    options=list(range(1, total_pgs + 1)),
                    label_visibility="collapsed",
                    key=jump_key,
                    on_change=on_jump_change,
                )

            c_next.button(
                next_label,
                use_container_width=True,
                disabled=not can_go_next,
                key=f"next_{page_state_key}",
                on_click=go_next_page,
            )

            st.markdown("---")
            start_i = (st.session_state[page_state_key] - 1) * pg_size
            page_grps = filtered_groups[start_i : start_i + pg_size]

            cols = st.columns(grid_cols)
            for i, grp in enumerate(page_grps):
                with cols[i % grid_cols]:
                    s_key = hashlib.md5(grp['primary']['full_path'].encode('utf-8')).hexdigest()
                    f_b64 = get_fast_thumb_b64(grp["primary"]["full_path"])

                    if f_b64:
                        safe_decade = urllib.parse.quote(st.session_state.selected_decade)
                        safe_tab = urllib.parse.quote(st.session_state.active_tab)
                        safe_theme = urllib.parse.quote(st.session_state.theme_name)

                        html_card = (
                            f'<a href="?detail={s_key}&page={st.session_state[page_state_key]}&decade={safe_decade}&tab={safe_tab}&theme={safe_theme}" target="_self" '
                            f'style="display: block; border-radius: 6px; padding: 4px; '
                            f'background: {theme["card_bg"]}; border: 1px solid {theme["border"]}; text-decoration: none;">'
                        )
                        html_card += f'<img src="data:image/jpeg;base64,{f_b64}" style="width:100%; border-radius:4px;">'

                        if grp["suffixes"]:
                            html_card += f'<div style="display:flex; gap:5px; margin-top:5px; justify-content:center; background:{theme["sidebar_bg"]}; padding:4px; border-radius:4px;">'
                            for b_key, b_rec in sorted(grp["suffixes"].items()):
                                b_b64 = get_fast_thumb_b64(b_rec["full_path"])
                                if b_b64:
                                    html_card += f'<img src="data:image/jpeg;base64,{b_b64}" style="width:25%; border:1px solid #999;">'
                            html_card += '</div>'
                        html_card += '</a>'
                        st.markdown(html_card, unsafe_allow_html=True)
            st.markdown("---")
        else:
            if search_query:
                st.info(f"No items found with handwriting or filenames matching '{search_query}'.")
            else:
                st.info(empty_msg)

# -------------------------------------------------------------
# SIDEBAR: GLOBAL SEARCH, ONE-CLICK WORKFLOW & GUIDED TAPE WIZARD
# -------------------------------------------------------------
def clear_all_search():
    st.session_state.global_search_input = ""
    st.session_state.active_audio_hit = None
    st.session_state.search_detail_view = None
    st.session_state.search_enlarged_label = None

def on_search_query_modified():
    st.session_state.search_detail_view = None
    st.session_state.search_enlarged_label = None

sidebar_search_raw = st.session_state.get("global_search_input", "")
search_query = sidebar_search_raw.strip().lower()


TIME_LIMIT_OPTIONS = {
    "Run until done (no limit)": None,
    "4 hours (max per step)": 14400,
    "1 hour (max per step)": 3600,
    "30 minutes (max per step)": 1800,
}

auto_expand_tools = False
if not ONLINE_READONLY:
    with st.sidebar.expander("⚙️ Administrative Tools", expanded=False):
        st.markdown("#### ⚡ Museum Update Workflow")

        total_mp3_cnt, missing_mp3_list = find_untranscribed_mp3s()
        queued_tape_items, _ = list_tape_queue_items()
        pending_info = estimate_pending_workflow()
        rem_b = pending_info["rem_backs"]
        rem_d = pending_info["rem_docs"]
        rem_p = pending_info["rem_photos_new"]
        drv_d = pending_info["drive_new_docs"]
        drv_p = pending_info["drive_new_photos"]
        rem_t = pending_info["rem_tapes"]

        if missing_mp3_list or queued_tape_items:
            if missing_mp3_list:
                st.warning(
                    f"🎙️ **{len(missing_mp3_list)} untranscribed MP3(s)** detected — open **1️⃣ Assign / Reassign Tapes** below."
                )
            if queued_tape_items:
                st.info(
                    f"📥 **{len(queued_tape_items)} tape(s) in worker queues** — once workers finish, click **2️⃣ Finish Tapes**."
                )
        if (drv_d + drv_p + rem_d + rem_b + rem_p) > 0:
            st.warning(
                f"🖼️ **New Scans/Letters Detected:** `{drv_d + rem_d}` letter/doc scan(s), `{rem_b}` photo back(s), "
                f"`{drv_p + rem_p}` new photo scan(s) — open **3️⃣ New Photos, Backs & Letters** below."
            )
        if not missing_mp3_list and not queued_tape_items and (drv_d + drv_p + rem_d + rem_b + rem_p + rem_t) == 0:
            st.success("✅ Archive is caught up! All scans & tapes processed.")

        st.caption(
            f"🎙️ **Unique MP3s:** `{total_mp3_cnt}` · **Pending Summaries:** `{rem_t}`\n\n"
            f"🖼️ **Pending Backs:** `{rem_b}` · **Letters/Docs:** `{drv_d + rem_d}` · **New Photos:** `{drv_p + rem_p}`"
        )
        st.markdown("---")
        with st.expander("📖 Workflow Guide (When to Run What)", expanded=False):
            st.caption(
                "**1. Added new MP3 tapes?** → Use **Step 1: Assign / Reassign Tapes** to send them to Worker 1 or Worker 2 (or move/pull back a queued tape).\n\n"
                "**2. Worker 1 or Worker 2 finished?** → Click **Step 2: Finish Tapes** to pull new `.json` transcripts, generate summaries, rebuild search, and back up.\n\n"
                "**3. Added new photos (with or without backs), backs, or letters?** → Click **Step 3: Process New Photos, Backs & Letters** to pull new Drive scans, read handwriting/letters if needed, and rebuild search."
            )

        selected_limit_label = st.selectbox(
            "⏱️ Runtime Limit:",
            list(TIME_LIMIT_OPTIONS.keys()),
            index=0,
            key="workflow_time_limit_sel",
        )
        selected_timeout_sec = TIME_LIMIT_OPTIONS[selected_limit_label]

        workflow_progress_box = st.empty()
        workflow_status_box = st.empty()
        workflow_live_log_box = st.empty()

        st.markdown("#### 1️⃣ Assign / Reassign Tapes")
        queued_names_lower = {q["file_name"].lower() for q in queued_tape_items}
        assign_candidates = []
        seen_assign_paths = set()
        for m_item in missing_mp3_list:
            if m_item["file_name"].lower() in queued_names_lower:
                continue
            rp = os.path.abspath(m_item["full_path"])
            if rp.lower() not in seen_assign_paths:
                seen_assign_paths.add(rp.lower())
                assign_candidates.append((f"🆕 {m_item['file_name']} (unassigned)", rp))
        for q_item in queued_tape_items:
            rp = os.path.abspath(str(q_item["path"]))
            if rp.lower() not in seen_assign_paths:
                seen_assign_paths.add(rp.lower())
                assign_candidates.append((f"📤 {q_item['file_name']} [in {q_item['queue_label']}]", rp))

        if assign_candidates:
            tape_choice_labels = [x[0] for x in assign_candidates]
            tape_path_by_label = {x[0]: x[1] for x in assign_candidates}
            sel_tape_lbl = st.selectbox("Select tape to assign or move:", tape_choice_labels, key="inapp_tape_sel")
            worker_targets = [qlabel for qlabel, _, _ in _get_worker_queue_dirs()] + ["Return to Main MP3 Folder"]
            sel_worker_lbl = st.selectbox("Target worker / folder:", worker_targets, key="inapp_worker_sel")
            if st.button("📤 Assign / Move Tape", use_container_width=True, key="btn_inapp_assign"):
                ok_mv, msg_mv = move_mp3_to_queue(tape_path_by_label[sel_tape_lbl], sel_worker_lbl)
                st.cache_data.clear()
                if ok_mv:
                    st.success(msg_mv)
                    st.rerun()
                else:
                    st.error(msg_mv)
        else:
            st.caption("No unassigned or queued MP3s waiting right now.")

        st.markdown("---")

        dell_q_items = [q for q in queued_tape_items if q.get("queue_name") == "queue_dell"]
        if dell_q_items:
            st.caption(f"🖥️ **{len(dell_q_items)} tape(s) queued for Main Dell** (`queue_dell`)")
            if st.button("🎙️ Transcribe Main Dell Queue Now", use_container_width=True, key="btn_run_main_dell_q"):
                bat_path = Path(APP_DIR) / "run_dell_tapes.bat"
                if bat_path.is_file():
                    _launch_minimized_console(["cmd.exe", "/c", str(bat_path)], APP_DIR)
                else:
                    drive_r = _get_drive_museum_root()
                    q_dell_dir = (drive_r / "MP3" / "queue_dell") if drive_r else (Path(APP_DIR) / "MP3" / "queue_dell")
                    arch_dir = (drive_r / "MP3") if drive_r else (Path(APP_DIR) / "MP3")
                    out_tx_dir = (drive_r / "transcripts") if drive_r else (Path(APP_DIR) / "transcripts")
                    py312_exe = r"C:\Users\troyt\AppData\Local\Programs\Python\Python312\python.exe"
                    py_cmd = py312_exe if os.path.isfile(py312_exe) else sys.executable
                    _launch_minimized_console(
                        [
                            py_cmd,
                            "-u",
                            str(Path(APP_DIR) / "transcribe_local_tapes.py"),
                            "--mp3-dir",
                            str(q_dell_dir),
                            "--archive-mp3-dir",
                            str(arch_dir),
                            "--out-dir",
                            str(out_tx_dir),
                            "--worker-name",
                            "main_dell",
                            "--model",
                            "large-v3",
                            "--threads",
                            "6",
                        ],
                        APP_DIR,
                    )
                workflow_status_box.success(
                    "Started Main Dell transcription minimized on your taskbar — your museum display stays clear and free to browse!"
                )

        st.markdown("#### 2️⃣ Finish Tapes")
        st.caption("Pulls finished worker `.json` transcripts, builds summaries, rebuilds search, and backs up.")
        if st.button("✅ Finish Tapes", type="primary", use_container_width=True, key="btn_wiz_finish"):
            py312_exe = r"C:\Users\troyt\AppData\Local\Programs\Python\Python312\python.exe"
            py_cmd = f'"{py312_exe}"' if os.path.isfile(py312_exe) else "py -3.12"
            bat_lines = [
                "@echo off",
                'cd /d "%~dp0"',
                "echo ========================================================",
                "echo  Pearl Stump Museum - Step 2: Finish Tapes",
                "echo ========================================================",
            ]
            if (Path(APP_DIR) / "collect_tapes.py").is_file():
                bat_lines.extend([
                    "echo [Step] Collecting finished transcripts from Drive...",
                    f"{py_cmd} -u collect_tapes.py",
                ])
            bat_lines.extend([
                "echo [Step] Summarizing new/updated tapes...",
                f"{py_cmd} -u generate_tape_summaries_v1.2.py",
                "echo [Step] Syncing archive JSON...",
                f"{py_cmd} -u sync_archive_json_v2.1.py",
                "echo [Step] Rebuilding search index...",
                f"{py_cmd} -u build_search_index_v1.4.py",
            ])
            if (Path(APP_DIR) / "backup_museum_to_drive.bat").is_file():
                bat_lines.extend([
                    "echo [Step] Backing up museum to Google Drive...",
                    'call "backup_museum_to_drive.bat"',
                ])
            bat_lines.extend([
                "echo.",
                "echo ========================================================",
                "echo  DONE! Refresh Pearl Stump Museum (F5) to view new tapes.",
                "echo ========================================================",
                "pause",
            ])
            step2_bat = Path(APP_DIR) / "run_step2_finish_tapes.bat"
            step2_bat.write_text("\r\n".join(bat_lines) + "\r\n", encoding="utf-8")
            _launch_minimized_console(["cmd.exe", "/c", str(step2_bat)], APP_DIR)
            st.session_state.show_tape_wizard = False
            workflow_status_box.success(
                "Started Step 2 (Finish Tapes) minimized on your taskbar — your museum display stays clear and free to browse!"
            )

        st.markdown("---")

        st.markdown("#### 3️⃣ New Photos, Backs & Letters")
        run_ocr_for_scans = st.checkbox(
            "Run handwriting/letter OCR on new backs & letters",
            value=bool((drv_d + rem_d + rem_b) > 0),
            help="Uncheck if you only added front-only photos without backs or letters to read.",
            key="step3_run_ocr_chk",
        )
        if st.button("🖼️ Process New Photos, Backs & Letters", use_container_width=True, key="btn_step3_scans"):
            try:
                py312_exe = r"C:\Users\troyt\AppData\Local\Programs\Python\Python312\python.exe"
                py_cmd = f'"{py312_exe}"' if os.path.isfile(py312_exe) else "py -3.12"
                found_bat = next(
                    (
                        b
                        for b in ("sync_and_rebuild_museum_v2.1.bat", "sync_and_rebuild_museum_v2.bat", "sync_and_rebuild_museum.bat")
                        if (Path(APP_DIR) / b).is_file()
                    ),
                    None,
                )
                bat_lines = [
                    "@echo off",
                    'cd /d "%~dp0"',
                    "echo ========================================================",
                    "echo  Pearl Stump Museum - Step 3: Photos, Backs ^& Letters",
                    "echo ========================================================",
                ]
                if found_bat:
                    bat_lines.extend([
                        "echo [Step] Pulling new Drive files ^& syncing...",
                        "set NO_PAUSE=1",
                            f'call "{found_bat}"',
                    ])
                if run_ocr_for_scans:
                    if (Path(APP_DIR) / "retranscribe_photo_backs.py").is_file():
                        bat_lines.extend([
                            "echo [Step] Transcribing new photo backs...",
                            f"{py_cmd} -u retranscribe_photo_backs.py",
                        ])
                    if (Path(APP_DIR) / "transcribe_documents_v1.3.py").is_file():
                        bat_lines.extend([
                            "echo [Step] Transcribing new letters ^& documents...",
                            f"echo 1| {py_cmd} -u transcribe_documents_v1.3.py",
                        ])
                bat_lines.extend([
                    "echo [Step] Syncing archive JSON...",
                    f"{py_cmd} -u sync_archive_json_v2.1.py",
                    "echo [Step] Rebuilding search index...",
                    f"{py_cmd} -u build_search_index_v1.4.py",
                    "echo.",
                    "echo ========================================================",
                    "echo  DONE! Refresh Pearl Stump Museum (F5) to view updates.",
                    "echo ========================================================",
                    "pause",
                ])
                step3_bat = Path(APP_DIR) / "run_step3_scans.bat"
                step3_bat.write_text("\r\n".join(bat_lines) + "\r\n", encoding="utf-8")
                creation_flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
                subprocess.Popen(
                    ["cmd.exe", "/c", str(step3_bat)],
                    cwd=APP_DIR,
                    creationflags=creation_flags,
                )
                workflow_status_box.success(
                    f"Launched {step3_bat.name} in a separate Command Prompt window — your browser stays free!"
                )
            except Exception as exc:
                workflow_status_box.error(f"Could not launch Step 3 console window: {exc}")

        st.markdown("---")

        st.markdown("---")
        from admin_move_panel import render_admin_move_panel
        render_admin_move_panel(get_current_viewed_item_hint, move_tape_out_of_museum, move_scan_group_out_of_museum, filename_to_detail_target, clear_detail_param)
        st.markdown("---")
        held_bundles = list_held_museum_bundles()
        st.markdown(f"#### 📦 Moved-Out / Hold Items ({len(held_bundles)})")
        if st.toggle("ℹ️ How to Use Move Out, Put Back & Re-Import", value=False, key="tog_hold_howto"):
            st.markdown(
                "**1. Move Out of Museum:** Open any tape, photo, or letter and use **Move Out of Museum**. "
                "Your original `.mp3`, `.tif`, `.jpg`, and `.json` files are moved into `Removed_From_Museum` untouched, "
                "and active folders are automatically verified clean.\n\n"
                "**2. ↩️ Put Back (Undo Mistake):** Returns all original files, database entries, and search results right back where they came from.\n\n"
                "**3. 🔄 Re-Import (Fresh Transcript & Summary):** Returns **only the media files** (`.mp3` or scan images) to their intake folder "
                "while leaving old transcripts/summaries out—and automatically sweeps any stray old JSONs—so Step 2 / Step 3 creates brand-new timestamps and summaries.\n\n"
                "**4. 📂 Open Folder:** Opens that item's folder in Windows Explorer so you can split MP3s or copy untouched files into another museum."
            )
        if not held_bundles:
            st.caption("No items are currently in the hold folder. Use 'Move Out of Museum' on any tape, photo, or letter to park it here safely.")
        else:
            st.caption("All files stay in their original MP3, TIF, JPG, or JSON formats inside Removed_From_Museum.")
            for b_idx, b_item in enumerate(held_bundles):
                when_str = b_item["moved_at"].replace("T", " ")[:16] if b_item["moved_at"] else "recently"
                files_list = b_item["files_on_disk"]
                files_summary = ", ".join(files_list[:4]) + (f" (+{len(files_list)-4} more)" if len(files_list) > 4 else "")
                st.markdown(
                    f"**{b_item['item_label']}** — moved out *{when_str}* because: *{b_item['reason_note']}*. "
                    f"Contains: `{files_summary or 'no files'}`."
                )
                hc1, hc2 = st.columns(2)
                with hc1:
                    if st.button("↩️ Put Back", key=f"hold_putback_{b_idx}_{b_item['bundle_id']}", use_container_width=True):
                        ok_r, msg_r = restore_held_bundle(b_item["bundle_dir"], reimport_media_only=False)
                        st.cache_data.clear()
                        if ok_r:
                            st.success(msg_r)
                            st.rerun()
                        else:
                            st.error(msg_r)
                with hc2:
                    if st.button("🔄 Re-Import", key=f"hold_reimp_{b_idx}_{b_item['bundle_id']}", use_container_width=True):
                        ok_ri, msg_ri = restore_held_bundle(b_item["bundle_dir"], reimport_media_only=True)
                        st.cache_data.clear()
                        if ok_ri:
                            st.success(msg_ri)
                            st.rerun()
                        else:
                            st.error(msg_ri)
                hc3, hc4 = st.columns(2)
                with hc3:
                    if st.button("📂 Open Folder", key=f"hold_open_{b_idx}_{b_item['bundle_id']}", use_container_width=True):
                        try:
                            os.startfile(b_item["bundle_dir"])
                        except Exception as exc:
                            st.error(str(exc))
                with hc4:
                    if b_item.get("kind") == "tape" and b_item.get("manifest", {}).get("tape_num") is not None:
                        if st.button("🔍 Verify Clean", key=f"hold_verify_{b_idx}_{b_item['bundle_id']}", use_container_width=True):
                            t_chk = int(b_item["manifest"]["tape_num"])
                            swept_now = _sweep_stray_tape_artifacts(
                                t_chk, bundle_dir=b_item["bundle_dir"], sweep_mp3=False
                            )
                            if swept_now:
                                st.warning(f"Found and swept {len(swept_now)} stray old JSON(s) for Tape {t_chk:03d} into this hold folder!")
                                st.rerun()
                            else:
                                st.success(f"Verified clean: 0 old JSONs remain in active folders for Tape {t_chk:03d}.")
                st.markdown("---")


        with st.expander("🌐 Google Colab GPU Script (Optional)", expanded=False):
            st.link_button("🌐 Open Google Colab", "https://colab.research.google.com/", use_container_width=True)
            target_names_py = json.dumps([m["file_name"] for m in missing_mp3_list])
            colab_snippet = (
                "# Paste into a Google Colab cell (Runtime -> T4 GPU)\n"
                "!pip install -q faster-whisper\n"
                "from google.colab import drive\n"
                "drive.mount('/content/drive')\n\n"
                "import os, json\n"
                "from faster_whisper import WhisperModel\n\n"
                "AUDIO_DIR = '/content/drive/MyDrive/Robey/Stump Family Pictures/TAPES'\n"
                "OUT_DIR = '/content/drive/MyDrive/Robey/Stump Family Pictures/transcripts'\n"
                "os.makedirs(OUT_DIR, exist_ok=True)\n"
                f"TARGET_FILES = set({target_names_py})\n\n"
                "model = WhisperModel('large-v3', device='cuda', compute_type='float16')\n"
                "for fname in sorted(TARGET_FILES):\n"
                "    src = os.path.join(AUDIO_DIR, fname)\n"
                "    if not os.path.exists(src):\n"
                "        continue\n"
                "    segs, info = model.transcribe(src, beam_size=5, vad_filter=True)\n"
                "    out_data = {'file_name': fname, 'language': info.language, 'segments': [{'start': round(s.start, 2), 'end': round(s.end, 2), 'text': s.text.strip()} for s in segs]}\n"
                "    with open(os.path.join(OUT_DIR, os.path.splitext(fname)[0] + '.json'), 'w', encoding='utf-8') as f:\n"
                "        json.dump(out_data, f, indent=2, ensure_ascii=False)\n"
            )
            st.code(colab_snippet, language="python")

        if st.button("🧹 Rescan Folders & Clear Cache", use_container_width=True, key="btn_step_cache"):
            st.cache_data.clear()
            st.rerun()
        st.markdown("---")
        st.caption("📌 **App Version:** `v9.12` · Pearl Stump Museum")

st.sidebar.markdown("---")
all_corr_entries = load_corrections_log()
pending_corr_entries = [c for c in all_corr_entries if c.get("status") == "pending"]
expander_lbl = (
    f"✏️ Report / Fix Error ({len(pending_corr_entries)} pending)"
    if pending_corr_entries
    else "✏️ Report / Fix Error"
)

is_corr_open = bool(st.session_state.get("corr_expander_open", False))
if False:
    components.html(r"\x3cscript\x3e(function(){const d=window.parent.document;const b=d.querySelector('[data-testid=stExpandSidebarButton] button, [data-testid=collapsedControl] button');if(b)b.click();})();\x3c/script\x3e", height=0)
with st.sidebar.expander(expander_lbl, expanded=is_corr_open):
    _pt = st.session_state.pop("_pending_corr_target", None)
    _ps=st.session_state.pop("_pending_corr_scope",None); st.session_state.update({"corr_scope_radio":"📄 Fix Only This Item (One-Off)"}) if _ps else None
    if _pt:
        st.session_state["corr_target_input"] = _pt
        st.session_state["_last_synced_corr_hint"] = _pt
    _pf = st.session_state.pop("_pending_corr_full_text", None)
    if _pf is not None:
        st.session_state["corr_full_edit_box"] = _pf
    _pt = st.session_state.pop("_pending_corr_target", None)
    _ps=st.session_state.pop("_pending_corr_scope",None); st.session_state.update({"corr_scope_radio":"📄 Fix Only This Item (One-Off)"}) if _ps else None
    if _pt:
        st.session_state["corr_target_input"] = _pt
        st.session_state["_last_synced_corr_hint"] = _pt
    _pf = st.session_state.pop("_pending_corr_full_text", None)
    if _pf is not None:
        st.session_state["corr_full_edit_box"] = _pf
    viewed_hint = get_current_viewed_item_hint()
    if viewed_hint and st.session_state.get("_last_synced_corr_hint") != viewed_hint:
        st.session_state["corr_target_input"] = viewed_hint
        st.session_state["_last_synced_corr_hint"] = viewed_hint

    corr_scope = st.radio(
        "Correction Scope:",
        [
            "🌍 Fix Everywhere & Remember (Global Spelling Rule)",
            "📄 Fix Only This Item (One-Off)",
        ],
        key="corr_scope_radio",
    )
    is_global_scope = corr_scope.startswith("🌍")

    if not is_global_scope:
        corr_target = st.text_input(
            "Selected Item (auto-filled when you click Fix on a card):",
            value=viewed_hint,
            placeholder="e.g., Tape 105 or RobeyStump368a.tif",
            key="corr_target_input",
        )
    else:
        corr_target = st.session_state.get("corr_target_input", viewed_hint)

    wrong_word_val = st.text_input(
        "Incorrect word or name:",
        placeholder="e.g., Edris",
        key="corr_wrong_word_input",
    )
    right_word_val = st.text_input(
        "Correct word or name:",
        placeholder="e.g., Edress",
        key="corr_right_word_input",
    )

    one_off_mode = "Word / Name Replacement"
    corr_full_edit = ""
    corr_problem = ""
    if not is_global_scope:
        one_off_mode = st.selectbox(
            "One-Off Action:",
            [
                "Word / Name Replacement",
                "Edit Full Sentence / Text",
                "Note Only (No Text Change)",
            ],
            key="corr_oneoff_mode",
        )
        if one_off_mode == "Edit Full Sentence / Text":
            corr_full_edit = st.text_area(
                "Corrected Full Text:",
                value=st.session_state.get("corr_prefill_full_text", ""),
                height=110,
                key="corr_full_edit_box",
            )
        elif one_off_mode == "Note Only (No Text Change)":
            corr_problem = st.text_area(
                "Note for review:",
                placeholder="e.g., That is Uncle Larry on the left.",
                height=75,
                key="corr_problem_input",
            )

    corr_who = "Troy"
    c_btn1, c_btn2 = st.columns(2)
    with c_btn1:
        if st.button("📝 Log for Review", use_container_width=True, key="btn_log_corr"):
            entries = load_corrections_log()
            if is_global_scope:
                if not wrong_word_val.strip() or not right_word_val.strip():
                    st.warning("Enter both the incorrect and correct spelling.")
                else:
                    entries.append({
                        "id": hashlib.md5(f"{datetime.now().isoformat()}_{wrong_word_val}".encode("utf-8")).hexdigest()[:10],
                        "submitted_at": datetime.now().isoformat(timespec="seconds"),
                        "submitted_by": corr_who,
                        "target": "ALL_MUSEUM_ITEMS",
                        "action": "Find & Replace Word/Name",
                        "problem": f"Global rule: {wrong_word_val.strip()} -> {right_word_val.strip()}",
                        "replacement_text": f"{wrong_word_val.strip()}|||{right_word_val.strip()}",
                        "status": "pending",
                    })
                    save_corrections_log(entries)
                    st.success("Global spelling fix logged for review!")
                    st.rerun()
            else:
                if not corr_target.strip():
                    st.warning("Click '✏️ Fix / Correct This' on an item first.")
                else:
                    act_map = {
                        "Word / Name Replacement": "Find & Replace Word/Name",
                        "Edit Full Sentence / Text": "Replace Transcript / Summary Text",
                        "Note Only (No Text Change)": "Note Only (No Text Change)",
                    }
                    rep_payload = (
                        f"{wrong_word_val.strip()}|||{right_word_val.strip()}"
                        if one_off_mode == "Word / Name Replacement"
                        else corr_full_edit.strip()
                    )
                    entries.append({
                        "id": hashlib.md5(f"{datetime.now().isoformat()}_{corr_target}".encode("utf-8")).hexdigest()[:10],
                        "submitted_at": datetime.now().isoformat(timespec="seconds"),
                        "submitted_by": corr_who,
                        "target": corr_target.strip(),
                        "action": act_map[one_off_mode],
                        "problem": corr_problem.strip() or f"{wrong_word_val.strip()} -> {right_word_val.strip()}",
                        "replacement_text": rep_payload,
                        "status": "pending",
                    })
                    save_corrections_log(entries)
                    st.success("Logged to corrections_log.json!")
                    st.rerun()

    with c_btn2:
        if st.button("✅ Apply & Save Now", use_container_width=True, key="btn_apply_corr_now"):
            entries = load_corrections_log()
            snap_uid = f"snap_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{hashlib.md5(os.urandom(8)).hexdigest()[:6]}"
            if is_global_scope:
                ok, msg = apply_global_spelling_fix(wrong_word_val, right_word_val, save_rule=True, snap_id=snap_uid)
                entries.append({
                    "id": hashlib.md5(f"{datetime.now().isoformat()}_{wrong_word_val}".encode("utf-8")).hexdigest()[:10],
                    "snapshot_id": snap_uid if ok else "",
                    "submitted_at": datetime.now().isoformat(timespec="seconds"),
                    "submitted_by": corr_who,
                    "target": "ALL_MUSEUM_ITEMS",
                    "item_context": viewed_hint,
                    "action": "Global Spelling Rule",
                    "problem": f"{wrong_word_val.strip()} -> {right_word_val.strip()}",
                    "replacement_text": f"{wrong_word_val.strip()}|||{right_word_val.strip()}",
                    "status": "approved" if ok else "failed",
                    "result": msg,
                })
                save_corrections_log(entries)
                if ok:
                    st.session_state["corr_expander_open"] = False
                    st.cache_data.clear()
                    st.success(f"{msg} (Snapshot saved — you can Undo anytime below.)")
                    st.rerun()
                else:
                    st.error(msg)
            else:
                if not corr_target.strip():
                    st.warning("Click '✏️ Fix / Correct This' on an item first.")
                else:
                    act_map = {
                        "Word / Name Replacement": "Find & Replace Word/Name",
                        "Edit Full Sentence / Text": "Replace Transcript / Summary Text",
                        "Note Only (No Text Change)": "Note Only (No Text Change)",
                    }
                    rep_payload = (
                        f"{wrong_word_val.strip()}|||{right_word_val.strip()}"
                        if one_off_mode == "Word / Name Replacement"
                        else corr_full_edit.strip()
                    )
                    ok, msg = apply_correction_to_files(
                        corr_target, act_map[one_off_mode], corr_problem, rep_payload, snap_id=snap_uid
                    )
                    _invalidate_ai_caches_for_target(corr_target)
                    entries.append({
                        "id": hashlib.md5(f"{datetime.now().isoformat()}_{corr_target}".encode("utf-8")).hexdigest()[:10],
                        "snapshot_id": snap_uid if ok else "",
                        "submitted_at": datetime.now().isoformat(timespec="seconds"),
                        "submitted_by": corr_who,
                        "target": corr_target.strip(),
                        "item_context": corr_target.strip(),
                        "action": act_map[one_off_mode],
                        "problem": corr_problem.strip() or f"{wrong_word_val.strip()} -> {right_word_val.strip()}",
                        "replacement_text": rep_payload,
                        "status": "approved" if ok else "failed",
                        "result": msg,
                    })
                    save_corrections_log(entries)
                    if ok:
                        st.session_state["corr_expander_open"] = False
                        st.cache_data.clear()
                        st.success(f"{msg} (Snapshot saved — you can Undo anytime below.)")
                        st.rerun()
                    else:
                        st.error(msg)

    applied_corr_entries = [c for c in reversed(all_corr_entries) if c.get("status") == "approved"]
    if applied_corr_entries:
        st.markdown("---")
        st.markdown("**↩️ Undo / Resend Recent Correction:**")
        recent_opts = {}
        for c_ent in applied_corr_entries[:12]:
            ts_short = str(c_ent.get("submitted_at") or "").replace("T", " ")[:16]
            lbl = f"{ts_short} · {c_ent.get('target')} ({c_ent.get('problem') or c_ent.get('action')})"
            recent_opts[lbl] = c_ent
        sel_undo_lbl = st.selectbox(
            "Select an applied correction to undo:",
            list(recent_opts.keys()),
            key="sel_undo_corr_box",
        )
        with st.expander("ℹ️ Which Undo Button Should I Pick?", expanded=False):
            st.caption("• **Put Back As It Was:** Reverses the fix completely and restores the original backup with no new edit.\n\n• **Undo & Fix Only This Item:** Reverses a broad/global fix first, then loads the form above in **One-Off** mode so you can apply it to just that single tape, photo, or letter.")
        u_c1, u_c2 = st.columns(2)
        with u_c1:
            if st.button("↩️ Put Back As It Was", use_container_width=True, key="btn_undo_only_corr"):
                chosen_e = recent_opts[sel_undo_lbl]
                ok_u, msg_u = undo_correction_entry(chosen_e)
                if ok_u:
                    entries = load_corrections_log()
                    for e in entries:
                        if e.get("id") == chosen_e.get("id"):
                            e["status"] = "undone"
                            e["undone_at"] = datetime.now().isoformat(timespec="seconds")
                    save_corrections_log(entries)
                    st.cache_data.clear()
                    st.success(msg_u)
                    st.rerun()
                else:
                    st.error(msg_u)
        with u_c2:
            if st.button("🔄 Undo & Fix Only This Item", use_container_width=True, key="btn_undo_resend_oneoff"):
                chosen_e = recent_opts[sel_undo_lbl]
                ok_u, msg_u = undo_correction_entry(chosen_e)
                if ok_u:
                    entries = load_corrections_log()
                    for e in entries:
                        if e.get("id") == chosen_e.get("id"):
                            e["status"] = "undone"
                            e["undone_at"] = datetime.now().isoformat(timespec="seconds")
                    save_corrections_log(entries)
                    w_old, r_old = _split_find_replace_pair(str(chosen_e.get("replacement_text") or ""))
                    tgt_guess = str(chosen_e.get("item_context") or "").strip()
                    if not tgt_guess or tgt_guess == "ALL_MUSEUM_ITEMS":
                        tgt_guess = viewed_hint
                    st.session_state["_pending_corr_scope"] = "One-Off"
                    if tgt_guess:
                        st.session_state["corr_target_input"] = tgt_guess
                    if w_old:
                        st.session_state["corr_wrong_word_input"] = w_old
                    if r_old:
                        st.session_state["corr_right_word_input"] = r_old
                    st.session_state["corr_expander_open"] = True; st.session_state["_pending_corr_scope"] = "One-Off"
                    st.cache_data.clear()
                    st.toast("Undid Global fix and pre-filled as One-Off — review and click Apply & Save Now!")
                    st.rerun()
                else:
                    st.error(msg_u)

    if pending_corr_entries:
        st.markdown("---")
        st.markdown(f"**Pending Approval ({len(pending_corr_entries)}):**")
        for p_idx, p_item in enumerate(pending_corr_entries):
            st.caption(
                f"• `{p_item.get('target')}` ({p_item.get('submitted_by')}, {p_item.get('submitted_at', '')[:10]}): "
                f"{p_item.get('problem') or p_item.get('action')}"
            )
            if p_item.get("replacement_text"):
                st.code(p_item["replacement_text"], language=None)
            ap_c1, ap_c2 = st.columns(2)
            with ap_c1:
                if st.button("Approve & Apply", key=f"appr_{p_item['id']}_{p_idx}", use_container_width=True):
                    ok, msg = apply_correction_to_files(
                        p_item.get("target", ""),
                        p_item.get("action", "Replace Transcript / Summary Text"),
                        p_item.get("problem", ""),
                        p_item.get("replacement_text", ""),
                    )
                    entries = load_corrections_log()
                    for e in entries:
                        if e.get("id") == p_item.get("id"):
                            e["status"] = "approved" if ok else "failed"
                            e["approved_at"] = datetime.now().isoformat(timespec="seconds")
                            e["result"] = msg
                    save_corrections_log(entries)
                    if ok:
                        st.cache_data.clear()
                        st.success(msg)
                        st.rerun()
                    else:
                        st.error(msg)
            with ap_c2:
                if st.button("Dismiss", key=f"dism_{p_item['id']}_{p_idx}", use_container_width=True):
                    entries = load_corrections_log()
                    for e in entries:
                        if e.get("id") == p_item.get("id"):
                            e["status"] = "dismissed"
                            e["dismissed_at"] = datetime.now().isoformat(timespec="seconds")
                    save_corrections_log(entries)
                    st.rerun()
# -------------------------------------------------------------
# TOP NAVIGATION BAR (Clean 3-Button Layout)
# -------------------------------------------------------------
def switch_to_tab(tab_name):
    st.session_state.global_search_input = ""
    st.session_state.active_audio_hit = None
    st.session_state.search_detail_view = None
    st.session_state.search_enlarged_label = None
    st.session_state.active_tab = tab_name
    clear_detail_param()

hdr_sp, hdr_pop = st.columns([4.4, 1.4])
with hdr_sp:
    st.markdown("## 🏛️ Lucille Pearl Stump Family Museum")
with hdr_pop:
    st.write("")
    with st.popover("⚙️ Settings", use_container_width=True):
        st.selectbox("🎨 Museum Color Theme:", theme_keys, index=current_theme_index, key="theme_selector", on_change=update_theme)
        st.radio("🖼️ Thumbnails Across:", [4, 6, 8], horizontal=True, key="grid_cols_shared")
col_nav1, col_nav2, col_nav3, col_nav4 = st.columns(4)
col_nav1.button(
    "🎙️ Audio Tapes",
    use_container_width=True,
    type="primary" if (st.session_state.active_tab == "tapes" and not search_query) else "secondary",
    on_click=switch_to_tab,
    args=("tapes",),
)
col_nav2.button(
    "🖼️ Photo Gallery",
    use_container_width=True,
    type="primary" if (st.session_state.active_tab == "photos" and not search_query) else "secondary",
    on_click=switch_to_tab,
    args=("photos",),
)
col_nav3.button(
    "📄 Letters & Docs",
    use_container_width=True,
    type="primary" if (st.session_state.active_tab == "docs" and not search_query) else "secondary",
    on_click=switch_to_tab,
    args=("docs",),
)
col_nav4.button(
    "🎬 Videos",
    use_container_width=True,
    type="primary" if (st.session_state.active_tab == "videos" and not search_query) else "secondary",
    on_click=switch_to_tab,
    args=("videos",),
)
st.markdown("---")
components.html(chr(60)+'script'+chr(62)+"(function(){var d=window.parent.document;if(d._afV3)return;d._afV3=1;function go(el){var ex=el&&el.closest?el.closest('[data-testid=stExpander]'):null;if(!ex)return;var t=(ex.innerText||'').toLowerCase();if(t.indexOf('archivist')<0&&t.indexOf('global search')<0)return;var n=0,iv=setInterval(function(){n++;var inp=ex.querySelector('input');if(inp&&inp.offsetParent!==null){inp.focus();clearInterval(iv);}if(n>=15)clearInterval(iv);},50);}d.addEventListener('toggle',function(e){go(e.target);},true);d.addEventListener('click',function(e){go(e.target);},true);})();"+chr(60)+'/script'+chr(62),height=0)
hub_c1, hub_c2 = st.columns(2)
with hub_c1:
    with st.expander("🔍 Global Search (Conversations, Names and Notes)", expanded=bool(st.session_state.get("global_search_input", "").strip())):
        st.caption("Type a name, tape number, or keyword and press Enter for instant index results.")
        gs_in, gs_clr = st.columns([4.4, 1])
        with gs_in:
            _pg=st.session_state.pop(chr(95)+chr(112)+chr(101)+chr(110)+chr(100)+chr(105)+chr(110)+chr(103)+chr(95)+chr(103)+chr(108)+chr(111)+chr(98)+chr(97)+chr(108)+chr(95)+chr(115)+chr(101)+chr(97)+chr(114)+chr(99)+chr(104),None); st.session_state.update({chr(103)+chr(108)+chr(111)+chr(98)+chr(97)+chr(108)+chr(95)+chr(115)+chr(101)+chr(97)+chr(114)+chr(99)+chr(104)+chr(95)+chr(105)+chr(110)+chr(112)+chr(117)+chr(116):_pg}) if _pg else None
            sidebar_search_raw = st.text_input("Search archive records:", placeholder="e.g., Thelma, Robey, 1947, Tape 061...", key="global_search_input", on_change=on_search_query_modified)
        with gs_clr:
            st.write("")
            st.write("")
            st.button("Clear", key="main_clr_srch", use_container_width=True, on_click=clear_all_search, disabled=not bool(sidebar_search_raw.strip()))
        st.caption("Matches across all cassette transcripts, summaries, photo backs, and letters.")
        search_query = sidebar_search_raw.strip().lower()
with hub_c2:
    render_ask_archivist_panel(
    db=db,
    sqlite_path=SEARCH_DB_PATH,
    app_dir=APP_DIR,
    format_mmss_fn=format_mmss,
    filename_to_detail_target=filename_to_detail_target,
    tape_by_num=tape_by_num,
)

# -------------------------------------------------------------
# UNIFIED GLOBAL SEARCH RESULTS (Conversation-Grouped)
# -------------------------------------------------------------
if sidebar_search_raw.strip():
    active_query = sidebar_search_raw.strip()
    detail_ctx = st.session_state.search_detail_view

    if detail_ctx:
        def back_to_search_results():
            st.session_state.search_detail_view = None
            st.session_state.search_enlarged_label = None

        if detail_ctx.get("kind") == "tape" and st.session_state.search_enlarged_label:
            inject_keyboard_navigation(escape_match_text="Back to Tape & Labels")
            nav_a, nav_b = st.columns(2)
            with nav_a:
                if st.button("⬅️ Back to Tape & Labels", key="srch_back_to_tape", use_container_width=True):
                    st.session_state.search_enlarged_label = None
                    st.rerun()
            with nav_b:
                st.button(
                    f"🔍 Back to Search Results (“{active_query}”)",
                    key="srch_back_from_enlarged_lbl",
                    use_container_width=True,
                    on_click=back_to_search_results,
                )
            st.markdown("---")
            st.image(get_safe_display_image(st.session_state.search_enlarged_label), use_container_width=True)
            st.markdown("---")

        elif detail_ctx.get("kind") == "tape":
            inject_keyboard_navigation(escape_match_text="Back to Search Results")
            top_c1, top_c2 = st.columns([3, 1])
            with top_c1:
                st.button(
                    f"⬅️ Back to Search Results (“{active_query}”)",
                    key="srch_back_from_tape",
                    use_container_width=True,
                    on_click=back_to_search_results,
                )
            with top_c2:
                st.button(
                    "✖️ Clear Search",
                    key="srch_clear_from_tape",
                    use_container_width=True,
                    on_click=clear_all_search,
                )
            st.markdown("---")

            t_num = detail_ctx.get("tape_num")
            matched_snippet = detail_ctx.get("matched_snippet") or ""
            tape_rec = (tape_by_num or {}).get(detail_ctx.get("tape_num"), {})
            tape_title = tape_rec.get("title") or detail_ctx.get("title") or f"Tape {t_num:03d}"

            st.header(f"📼 Tape {t_num:03d} — {tape_title}")
            if tape_rec.get("summary_details"):
                st.caption(f"People & Notes: {tape_rec.get('summary_details')}")

            matched_audio, matched_labels = get_grouped_tape_media(t_num)
            col_audio, col_label = st.columns([1.35, 1])

            with col_audio:
                if matched_audio:
                    for a in matched_audio:
                        st.markdown(f"##### {a['label']} (`{os.path.basename(a['path'])}`)")
                        st.caption("⏮️ Full Conversation Recording (00:00 to end)")
                        render_audio_with_timestamp(a["path"], start_sec=0, autoplay=False)
                else:
                    st.info(f"🎵 Drop `Stump{t_num:03d}.mp3` into the TAPES folder to play audio.")

                if matched_snippet:
                    st.markdown(
                        f"""
                        <div class="search-card" style="margin-top:10px;">
                            <div style="font-weight:700; margin-bottom:4px;">🎯 Matched Conversation Summary</div>
                            <div style="font-size:0.95rem; line-height:1.5;">{matched_snippet}</div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )

                _tape_terms = list(st.session_state.get("archivist_highlight_terms") or []) + list((st.session_state.get("archivist_last_result") or {}).get("terms") or [])
                if not re.match(r"^tape\s*\d+$", active_query.strip(), re.I):
                    _tape_terms = [active_query] + _tape_terms
                _tape_terms = list(dict.fromkeys(x.strip() for x in _tape_terms if isinstance(x, str) and len(x.strip()) >= 2))
                _hl_query_str = " ".join(_tape_terms)
                query_ts_block = build_query_matched_timestamp_block(load_raw_whisper_segments_by_tape().get(t_num, []), _hl_query_str)
                if query_ts_block:
                    _rx_ts = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in _tape_terms) + r")\w*\b", re.I) if _tape_terms else None
                    _ts_html = _rx_ts.sub(lambda m: "<mark style='background:#facc15;color:#111827;padding:0 3px;border-radius:3px;font-weight:700;'>" + m.group(0) + "</mark>", query_ts_block) if _rx_ts else query_ts_block
                    st.markdown("<div class='museum-transcript-box' style='margin-bottom:10px;'>" + _ts_html + "</div>", unsafe_allow_html=True)
                elif _hl_query_str:
                    st.caption(f"*(No direct Whisper transcript line matched “{_hl_query_str}” on Tape {t_num:03d} — match came from the tape summary or label.)*")
                st.markdown("##### 📝 Full Tape Summary & General Reference Timestamps")
                st.markdown("<style>div[data-testid=stImage] img{max-height:240px;width:auto;max-width:100%;object-fit:contain;margin:0 auto;}</style>", unsafe_allow_html=True)
                _ht = list(st.session_state.get("archivist_highlight_terms") or []) + list((st.session_state.get("archivist_last_result") or {}).get("terms") or [])
                if not re.match(r"^tape\s*\d+$", active_query.strip(), re.I):
                    _ht = [active_query] + _ht
                _ts = list(dict.fromkeys(x.strip() for x in _ht if isinstance(x, str) and len(x.strip()) >= 2))
                _rx = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in _ts) + r")\w*\b", re.I) if _ts else None
                _tv = tape_rec.get("key_conversational_details") or "No detailed summary recorded yet for this tape."
                _tv = _rx.sub(lambda m: "<mark style='background:#facc15;color:#111827;padding:0 3px;border-radius:3px;font-weight:700;'>" + m.group(0) + "</mark>", _tv) if _rx else _tv
                st.markdown("<div id='stump-tape-notes' class='museum-transcript-box'>" + _tv + "</div>", unsafe_allow_html=True)
                render_full_tape_transcript_expander(t_num, "srch_tx", hl_terms=_tape_terms)
                components.html("<script>function go(){var d=parent.document,e=d.querySelector('#stump-tape-notes mark')||d.getElementById('stump-tape-notes');if(e)e.scrollIntoView({behavior:'smooth',block:'center'});}setTimeout(go,300);setTimeout(go,850);</script><!--" + str(time.time()) + "-->", height=0)

            with col_label:
                st.markdown("##### 🏷️ Cassette Tape & Box Labels")
                if matched_labels:
                    lbl_cols = st.columns(min(2, max(1, len(matched_labels))))
                    for l_idx, lbl_item in enumerate(matched_labels):
                        with lbl_cols[l_idx % len(lbl_cols)]:
                            fast_thumb = get_fast_thumb_path(lbl_item["source"])
                            st.image(fast_thumb, caption=lbl_item["name"], use_container_width=True)
                            if st.button(
                                "🔍 Enlarge Label",
                                key=f"srch_enl_{t_num}_{l_idx}",
                                use_container_width=True,
                            ):
                                st.session_state.search_enlarged_label = lbl_item["source"]
                                st.rerun()
                else:
                    st.info("No cassette label scan matched this tape number.")
            st.markdown("---")

        elif detail_ctx.get("kind") == "scan":
            target = detail_ctx.get("target") or {}
            scan_list = detail_ctx.get("scan_list") or []
            cur_idx = int(detail_ctx.get("scan_idx", -1))
            if cur_idx < 0 or cur_idx >= len(scan_list):
                cur_dk = target.get("detail_key")
                cur_idx = next((i for i, x in enumerate(scan_list) if x.get("detail_key") == cur_dk), -1)
            has_prev = cur_idx > 0
            has_next = 0 <= cur_idx < len(scan_list) - 1
            inject_keyboard_navigation(
                prev_match_text="Previous Result" if has_prev else None,
                next_match_text="Next Result" if has_next else None,
                escape_match_text="Back to Search Results",
            )
            if len(scan_list) > 1 and cur_idx >= 0:
                st.caption(f"Search Scan Result {cur_idx + 1} of {len(scan_list)} — use ⬅️ / ➡️ arrow keys to step through results, or Esc to return")
            nav_s1, nav_s2, top_c1, top_c2, top_c3 = st.columns([1.2, 1.2, 2.2, 1.5, 0.9])
            with nav_s1:
                def go_prev_srch_scan(sl=scan_list, ci=cur_idx):
                    st.session_state.search_detail_view = {"kind": "scan", "target": sl[ci - 1], "scan_list": sl, "scan_idx": ci - 1}
                st.button("⬅️ Previous Result", key="srch_prev_scan", disabled=not has_prev, use_container_width=True, on_click=go_prev_srch_scan)
            with nav_s2:
                def go_next_srch_scan(sl=scan_list, ci=cur_idx):
                    st.session_state.search_detail_view = {"kind": "scan", "target": sl[ci + 1], "scan_list": sl, "scan_idx": ci + 1}
                st.button("Next Result ➡️", key="srch_next_scan", disabled=not has_next, use_container_width=True, on_click=go_next_srch_scan)
            with top_c1:
                st.button(
                    f"🔍 Back to Search Results (“{active_query}”)",
                    key="srch_back_from_scan",
                    use_container_width=True,
                    on_click=back_to_search_results,
                )
            with top_c2:
                tab_lbl = "📄 Open in Letters & Docs Tab" if target.get("tab") == "docs" else "🖼️ Open in Photo Gallery Tab"
                def jump_to_gallery_tab(t=target):
                    st.session_state.global_search_input = ""
                    st.session_state.active_audio_hit = None
                    st.session_state.search_detail_view = None
                    st.session_state.search_enlarged_label = None
                    st.session_state.active_tab = t["tab"]
                    if t["tab"] == "photos" and t["decade"] in DECADES:
                        st.session_state.selected_decade = t["decade"]
                    set_detail_param(t["detail_key"])

                st.button(
                    tab_lbl,
                    key="srch_jump_to_tab",
                    use_container_width=True,
                    on_click=jump_to_gallery_tab,
                )
            with top_c3:
                st.button(
                    "✖️ Clear Search",
                    key="srch_clear_from_scan",
                    use_container_width=True,
                    on_click=clear_all_search,
                )

            st.markdown("---")
            target = detail_ctx.get("target") or {}
            group = target.get("group")
            item_lbl = "Document" if target.get("tab") == "docs" else "Photo"
            if group:
                render_group_detail_columns(group, item_label=item_lbl)
            else:
                st.warning("Could not load the selected scan details.")
            st.markdown("---")

    else:
        hdr_col1, hdr_col2 = st.columns([4, 1])
        with hdr_col1:
            inject_keyboard_navigation(escape_match_text="Clear")
            st.header(f"🔍 Search Results for “{active_query}”")
        with hdr_col2:
            st.button("✖️ Clear Search", key="top_clear_search_btn", use_container_width=True, on_click=clear_all_search)

        active_cat = st.session_state.search_category
        raw_fts_check = build_fts_query(active_query)

        if not os.path.exists(SEARCH_DB_PATH):
            st.warning("Search index not built yet. Click 'Sync from Drive & Rebuild Museum' or 'Update Everything' in the sidebar.")
        elif not raw_fts_check:
            st.info("Enter a search term to search the archive.")
        else:
            conn = sqlite3.connect(SEARCH_DB_PATH)
            err_msg = ""
            try:
                cur = conn.cursor()
                count_rows = cur.execute(
                    "SELECT item_type, COUNT(*) FROM archive_fts WHERE archive_fts MATCH ? GROUP BY item_type",
                    (raw_fts_check,),
                ).fetchall()
                db_counts = {r[0]: int(r[1]) for r in count_rows}

                adj_photo_cnt = db_counts.get("photo", 0) + db_counts.get("person_note", 0) + db_counts.get("decade_note", 0)
                adj_doc_cnt = db_counts.get("document", 0)

                doc_rows_for_reclass = cur.execute(
                    """
                    SELECT item_type, item_id, file_name, file_path, group_label,
                           start_sec, end_sec, title, people_or_tags,
                           snippet(archive_fts, 9, '__HL_START__', '__HL_END__', ' … ', 65) AS body_snip,
                           snippet(archive_fts, 7, '__HL_START__', '__HL_END__', ' … ', 20) AS title_snip
                    FROM archive_fts
                    WHERE archive_fts MATCH ? AND item_type = 'document'
                    ORDER BY bm25(archive_fts, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 2.5, 1.5, 1.0)
                    LIMIT 300
                    """,
                    (raw_fts_check,),
                ).fetchall()

                reclassified_to_photos = []
                remaining_docs = []
                for r in doc_rows_for_reclass:
                    fn_l = (r[2] or "").lower()
                    t_map = filename_to_detail_target.get(fn_l)
                    rec_obj = {
                        "item_type": r[0], "item_id": r[1], "file_name": r[2], "file_path": r[3],
                        "group_label": r[4], "start_sec": float(r[5] or 0.0), "end_sec": float(r[6] or 0.0),
                        "title": r[7] or "", "people_or_tags": r[8] or "", "body_snip": r[9] or "",
                        "title_snip": r[10] or "", "_target": t_map,
                    }
                    if t_map and t_map.get("tab") == "photos":
                        rec_obj["_bucket"] = "photos"
                        reclassified_to_photos.append(rec_obj)
                        adj_photo_cnt += 1
                        adj_doc_cnt = max(0, adj_doc_cnt - 1)
                    else:
                        rec_obj["_bucket"] = "docs"
                        remaining_docs.append(rec_obj)

                def fetch_type_rows(types_tuple, lim):
                    ph = ",".join("?" for _ in types_tuple)
                    q_rows = cur.execute(
                        f"""
                        SELECT item_type, item_id, file_name, file_path, group_label,
                               start_sec, end_sec, title, people_or_tags,
                               snippet(archive_fts, 9, '__HL_START__', '__HL_END__', ' … ', 65) AS body_snip,
                               snippet(archive_fts, 7, '__HL_START__', '__HL_END__', ' … ', 20) AS title_snip
                        FROM archive_fts
                        WHERE archive_fts MATCH ? AND item_type IN ({ph})
                        ORDER BY bm25(archive_fts, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 2.5, 1.5, 1.0)
                        LIMIT ?
                        """,
                        (raw_fts_check, *types_tuple, lim),
                    ).fetchall()
                    out = []
                    for r in q_rows:
                        fn_l = (r[2] or "").lower()
                        t_map = filename_to_detail_target.get(fn_l) if r[0] in ("photo", "document") else None
                        out.append({
                            "item_type": r[0], "item_id": r[1], "file_name": r[2], "file_path": r[3],
                            "group_label": r[4], "start_sec": float(r[5] or 0.0), "end_sec": float(r[6] or 0.0),
                            "title": r[7] or "", "people_or_tags": r[8] or "", "body_snip": r[9] or "",
                            "title_snip": r[10] or "", "_target": t_map,
                        })
                    return out

                cnt_tapes = db_counts.get("tape_summary", 0) + db_counts.get("audio_passage", 0)
                total_all = cnt_tapes + adj_photo_cnt + adj_doc_cnt

                f_cols = st.columns(4)
                filter_defs = [
                    ("all", f"All ({total_all})"),
                    ("tapes", f"📼 Conversations / Summaries ({cnt_tapes})"),
                    ("docs", f"✍️ Letters & Docs ({adj_doc_cnt})"),
                    ("photos", f"🖼️ Photos & Notes ({adj_photo_cnt})"),
                ]
                for i, (cat_key, cat_lbl) in enumerate(filter_defs):
                    if f_cols[i].button(
                        cat_lbl,
                        key=f"fcat_{cat_key}",
                        use_container_width=True,
                        type="primary" if active_cat == cat_key else "secondary",
                    ):
                        st.session_state.search_category = cat_key
                        st.rerun()

                st.markdown("---")

                if active_cat == "photos":
                    direct_photos = fetch_type_rows(("photo", "person_note", "decade_note"), 300)
                    for dp in direct_photos:
                        dp["_bucket"] = "photos"
                    raw_visible = reclassified_to_photos + direct_photos
                elif active_cat == "docs":
                    raw_visible = remaining_docs
                elif active_cat in ("tapes", "audio"):
                    raw_visible = fetch_type_rows(("tape_summary", "audio_passage"), 350)
                    for vr in raw_visible:
                        vr["_bucket"] = "tapes"
                else:
                    t_rows = fetch_type_rows(("tape_summary", "audio_passage"), 250)
                    for tr in t_rows:
                        tr["_bucket"] = "tapes"
                    p_rows = fetch_type_rows(("photo", "person_note", "decade_note"), 120)
                    for pr in p_rows:
                        pr["_bucket"] = "photos"
                    raw_visible = (t_rows + reclassified_to_photos + p_rows + remaining_docs)[:450]

            except sqlite3.OperationalError as exc:
                err_msg = f"Search syntax error ({exc}). Try simpler keywords without punctuation."
                raw_visible = []
            finally:
                conn.close()

            grouped_visible = group_search_rows_by_conversation(raw_visible, active_query)

            if err_msg:
                st.warning(err_msg)
            elif not grouped_visible:
                st.info(f"No matches found for **'{active_query}'** in this category.")
            else:
                if total_all > len(raw_visible):
                    st.caption(f"Showing {len(grouped_visible)} grouped results ({len(raw_visible)} of {total_all} hits) — use the category buttons above to filter.")

                _spg_sz = 20
                _spg_tot = max(1, (len(grouped_visible) + _spg_sz - 1) // _spg_sz)
                st.session_state.setdefault("search_res_page", 1)
                if st.session_state.search_res_page > _spg_tot or st.session_state.search_res_page < 1:
                    st.session_state.search_res_page = 1
                _spg_start = (st.session_state.search_res_page - 1) * _spg_sz
                _spg_end = min(len(grouped_visible), _spg_start + _spg_sz)
                _page_entries = grouped_visible[_spg_start:_spg_end]
                if _spg_tot > 1:
                    _pnav1, _pnav2, _pnav3 = st.columns([1.2, 2.6, 1.2])
                    with _pnav1:
                        if st.button("Prev Results", disabled=(st.session_state.search_res_page <= 1), use_container_width=True, key="spg_prev"):
                            st.session_state.search_res_page -= 1; st.rerun()
                    with _pnav2:
                        st.caption(f"Showing {_spg_start+1}-{_spg_end} of {len(grouped_visible)} grouped results (Page {st.session_state.search_res_page} of {_spg_tot})")
                    with _pnav3:
                        if st.button("Next Results", disabled=(st.session_state.search_res_page >= _spg_tot), use_container_width=True, key="spg_next"):
                            st.session_state.search_res_page += 1; st.rerun()

                scan_targets_ordered = []
                _seen_scan_dks = set()
                for _e in _page_entries:
                    if _e.get("kind") != "tape_conversation":
                        _t = (_e.get("row") or {}).get("_target")
                        _dk = _t.get("detail_key") if isinstance(_t, dict) else None
                        if _t and _dk and _dk not in _seen_scan_dks:
                            _seen_scan_dks.add(_dk)
                            scan_targets_ordered.append(_t)

                for _rel_idx, entry in enumerate(_page_entries):
                    idx = _spg_start + _rel_idx
                    if entry.get("kind") == "tape_conversation":
                        t_num = entry.get("tape_num")
                        title_html = safe_highlight_html(entry["title_snip"] or entry["title"])
                        summary_html = safe_highlight_html(entry["summary_snip"]) if entry.get("summary_snip") else ""
                        _clean_ps = [p for p in (entry.get("passage_snips") or []) if len(re.sub(r"[\w\s]", "", p).split()) >= 3 and not re.search(r"\b(\w+)(?:[\s.,!?]+\1){3,}", p, re.I)]
                        passages_html = [safe_highlight_html(p) for p in _clean_ps]
                        badge = f"📼 {entry['item_id']} Conversation"

                        body_blocks = []
                        if summary_html:
                            body_blocks.append(f"<div>{summary_html}</div>")
                        if passages_html:
                            joined_p = "<br>• ".join(passages_html)
                            body_blocks.append(f"<div style='margin-top:6px; font-size:0.9rem; opacity:0.92;'><strong>Spoken excerpts:</strong><br>• {joined_p}</div>")
                        if entry.get("ts_block"):
                            body_blocks.append(f"<div style='margin-top:8px; font-size:0.88rem;'>{html.escape(entry['ts_block']).replace(chr(10), '<br>')}</div>")
                        body_html = "".join(body_blocks) or "<div>Matched in tape archive.</div>"

                        st.markdown(
                            f"""
                            <div class="search-card">
                                <div style="margin-bottom:6px;">
                                    <span class="search-badge">{html.escape(badge)}</span>
                                    <strong>{title_html}</strong>
                                </div>
                                <div style="font-size:0.95rem; line-height:1.5;">{body_html}</div>
                            </div>
                            """,
                            unsafe_allow_html=True,
                        )

                        mp3_path = audio_path_by_name.get((entry.get("file_name") or "").lower())
                        hit_key = f"conv_{idx}_{entry['item_id']}"
                        act_c1, act_c2, act_c3 = st.columns([1.3, 1.5, 2.2])
                        with act_c1:
                            if mp3_path:
                                is_playing = (st.session_state.active_audio_hit == hit_key)
                                if st.button(
                                    "⏹️ Hide Player" if is_playing else f"▶️ Play {entry['item_id']}",
                                    key=f"btn_{hit_key}",
                                    use_container_width=True,
                                ):
                                    st.session_state.active_audio_hit = None if is_playing else hit_key
                                    st.rerun()
                        with act_c2:
                            if t_num:
                                def open_tape_from_conv(tn=t_num, ttl=entry["title"], snip=summary_html):
                                    st.session_state.active_audio_hit = None
                                    st.session_state.search_enlarged_label = None
                                    st.session_state.search_detail_view = {
                                        "kind": "tape",
                                        "tape_num": tn,
                                        "start_sec": 0.0,
                                        "title": ttl,
                                        "matched_snippet": snip,
                                    }

                                st.button(
                                    f"📼 Open Tape {t_num:03d} & Labels",
                                    key=f"opentape_{hit_key}",
                                    use_container_width=True,
                                    on_click=open_tape_from_conv,
                                )
                        with act_c3:
                            if mp3_path and st.session_state.active_audio_hit == hit_key:
                                render_audio_with_timestamp(mp3_path, start_sec=0, autoplay=True)
                        continue

                    item = entry["row"]
                    itype = item["item_type"]
                    target = item.get("_target")
                    is_photo_back = bool(
                        target and target.get("tab") == "photos" and (target.get("is_back_scan") or itype == "document")
                    )
                    title_html = safe_highlight_html(item["title_snip"] or item["title"])
                    body_html = safe_highlight_html(item["body_snip"])

                    if is_photo_back:
                        front_nm = target.get("primary_name") or item["file_name"]
                        dec_lbl = target.get("decade") or item["group_label"]
                        badge = f"🖼️ Photo Back Note ({item['file_name']} → Front: {front_nm} | {dec_lbl})"
                    elif itype == "document":
                        badge = f"✍️ Letter / Doc ({item['file_name']})"
                    elif itype == "photo":
                        badge = f"🖼️ Photo ({item['group_label']})"
                    elif itype == "person_note":
                        badge = "👤 Verified Directory"
                    else:
                        badge = f"📜 {item['group_label']}"

                    if itype in ("photo", "document") and target:
                        card_col_txt, card_col_img = st.columns([3.3, 1.2])
                        with card_col_txt:
                            st.markdown(
                                f"""
                                <div class="search-card">
                                    <div style="margin-bottom:6px;">
                                        <span class="search-badge">{html.escape(badge)}</span>
                                        <strong>{title_html}</strong>
                                    </div>
                                    <div style="font-size:0.95rem; line-height:1.5;">{body_html}</div>
                                </div>
                                """,
                                unsafe_allow_html=True,
                            )
                        with card_col_img:
                            front_b64 = get_fast_thumb_b64(target["primary_path"])
                            back_b64 = (
                                get_fast_thumb_b64(target["matched_path"])
                                if target.get("is_back_scan") and target.get("matched_path") != target.get("primary_path")
                                else None
                            )
                            if front_b64 and back_b64:
                                s_lbl = target.get("suffix_label") or "Back"
                                st.markdown(
                                    f"""
                                    <div style="display:flex; gap:6px; align-items:flex-start; background:{theme['card_bg']}; border:1px solid {theme['border']}; border-radius:8px; padding:6px;">
                                        <div style="flex:1; text-align:center;">
                                            <img src="data:image/jpeg;base64,{front_b64}" style="width:100%; max-height:95px; object-fit:cover; border-radius:4px;">
                                            <div style="font-size:0.72rem; opacity:0.85; margin-top:2px;">Front</div>
                                        </div>
                                        <div style="flex:1; text-align:center;">
                                            <img src="data:image/jpeg;base64,{back_b64}" style="width:100%; max-height:95px; object-fit:cover; border-radius:4px;">
                                            <div style="font-size:0.72rem; opacity:0.85; margin-top:2px;">Back {html.escape(s_lbl)}</div>
                                        </div>
                                    </div>
                                    """,
                                    unsafe_allow_html=True,
                                )
                            elif front_b64:
                                cap_txt = "Front Photo" if target.get("tab") == "photos" else "Document Scan"
                                st.markdown(
                                    f"""
                                    <div style="text-align:center; background:{theme['card_bg']}; border:1px solid {theme['border']}; border-radius:8px; padding:6px;">
                                        <img src="data:image/jpeg;base64,{front_b64}" style="width:100%; max-height:95px; object-fit:contain; border-radius:4px;">
                                        <div style="font-size:0.72rem; opacity:0.85; margin-top:2px;">{cap_txt}</div>
                                    </div>
                                    """,
                                    unsafe_allow_html=True,
                                )
                    else:
                        st.markdown(
                            f"""
                            <div class="search-card">
                                <div style="margin-bottom:6px;">
                                    <span class="search-badge">{html.escape(badge)}</span>
                                    <strong>{title_html}</strong>
                                </div>
                                <div style="font-size:0.95rem; line-height:1.5;">{body_html}</div>
                            </div>
                            """,
                            unsafe_allow_html=True,
                        )

                    if itype in ("photo", "document"):
                        if target:
                            act_c1, act_c2 = st.columns([1.8, 3.2])
                            with act_c1:
                                if is_photo_back:
                                    lbl = "🖼️ View Front Photo & Back Note"
                                elif target.get("tab") == "docs":
                                    lbl = "📄 View Letter Scan"
                                else:
                                    lbl = "🖼️ View Photo Scan"

                                def open_scan_from_search(t=target, sl=scan_targets_ordered):
                                    st.session_state.active_audio_hit = None
                                    st.session_state.search_enlarged_label = None
                                    _dk = t.get("detail_key") if isinstance(t, dict) else None
                                    _sidx = next((i for i, x in enumerate(sl) if x.get("detail_key") == _dk), 0)
                                    st.session_state.search_detail_view = {
                                        "kind": "scan",
                                        "target": t,
                                        "scan_list": sl,
                                        "scan_idx": _sidx,
                                    }

                                st.button(
                                    lbl,
                                    key=f"open_{itype}_{idx}_{item['file_name']}",
                                    use_container_width=True,
                                    on_click=open_scan_from_search,
                                )
                            with act_c2:
                                if is_photo_back:
                                    st.caption(
                                        f"Matched Back: `{item['file_name']}` | Front Photo: `{target.get('primary_name')}` | Folder: `{target.get('decade')}`"
                                    )
                                else:
                                    st.caption(f"File: `{item['file_name']}` | Folder: `{item['group_label']}`")

# -------------------------------------------------------------
# TAB 1: AUDIO TAPES (WITH PAGINATION & FULL SUMMARIES + TIMESTAMP REFS)
# -------------------------------------------------------------
elif st.session_state.active_tab == "tapes":
    st.header("🎙️ Audio Tape Archives & Handwritten Cassette Labels")
    clean_tape_list = db.get("tape_catalog", [])
    if search_query:
        clean_tape_list = [t for t in clean_tape_list if search_query in str(t).lower()]

    if st.session_state.enlarged_label:
        inject_keyboard_navigation(escape_match_text="Back to Tape List")
        if st.button("⬅️ Back to Tape List", use_container_width=True):
            st.session_state.enlarged_label = None
            st.rerun()
        st.markdown("---")
        st.image(get_safe_display_image(st.session_state.enlarged_label), use_container_width=True)
        st.markdown("---")
    else:
        if not clean_tape_list and search_query:
            st.info(f"No audio tape summaries matched '{search_query}'.")
        elif clean_tape_list:
            tapes_per_page = 10
            total_tape_pgs = max(1, (len(clean_tape_list) + tapes_per_page - 1) // tapes_per_page)

            if st.session_state.tape_page_num > total_tape_pgs or st.session_state.tape_page_num < 1:
                st.session_state.tape_page_num = 1

            st.session_state["tape_jump_sel"] = st.session_state.tape_page_num

            def go_prev_tapes():
                if st.session_state.tape_page_num > 1:
                    st.session_state.tape_page_num -= 1
                    st.session_state["tape_jump_sel"] = st.session_state.tape_page_num

            def go_next_tapes(max_p=total_tape_pgs):
                if st.session_state.tape_page_num < max_p:
                    st.session_state.tape_page_num += 1
                    st.session_state["tape_jump_sel"] = st.session_state.tape_page_num

            st.session_state.setdefault("tape_page_num", 1)
            def on_tape_jump_change():
                st.session_state["tape_page_num"] = st.session_state.get("tape_jump_sel", st.session_state.get("tape_page_num", 1))

            inject_keyboard_navigation(prev_match_text="Previous Tapes", next_match_text="Next Tapes")

            t_prev, t_txt, t_next = st.columns([1, 2, 1])
            t_prev.button(
                "⬅️ Previous Tapes",
                use_container_width=True,
                disabled=st.session_state.tape_page_num <= 1,
                on_click=go_prev_tapes,
            )

            with t_txt:
                t_col1, t_col2 = st.columns([1.5, 1])
                t_col1.markdown(
                    f"<div style='text-align:right; font-weight:bold; margin-top:8px;'>Page {st.session_state.tape_page_num} of {total_tape_pgs} &nbsp;|&nbsp; Jump:</div>",
                    unsafe_allow_html=True
                )
                t_col2.selectbox(
                    "Tape Jump",
                    options=list(range(1, total_tape_pgs + 1)),
                    label_visibility="collapsed",
                    key="tape_jump_sel",
                    on_change=on_tape_jump_change,
                )

            t_next.button(
                "Next Tapes ➡️",
                use_container_width=True,
                disabled=st.session_state.tape_page_num >= total_tape_pgs,
                on_click=go_next_tapes,
            )

            st.markdown("---")
            start_i = (st.session_state.tape_page_num - 1) * tapes_per_page
            page_tapes = clean_tape_list[start_i : start_i + tapes_per_page]

            for idx, tape in enumerate(page_tapes):
                num_match = re.search(r'\d+', tape.get('source_id', ''))
                tape_num = int(num_match.group(0)) if num_match else (idx + 1)

                matched_audio, matched_labels = get_grouped_tape_media(tape_num)

                with st.expander(f"📼 {tape.get('title', f'Tape {tape_num:03d}')}"):
                    col_audio, col_label = st.columns([1.3, 1])
                    with col_audio:
                        if matched_audio:
                            for a in matched_audio:
                                render_audio_with_timestamp(a["path"], start_sec=0, autoplay=False)
                        else:
                            st.info(f"🎵 Drop `Stump{tape_num:03d}.mp3` here.")
                        st.markdown(f"**Details:**\n\n{tape.get('key_conversational_details', 'N/A')}")
                        render_full_tape_transcript_expander(tape_num, "tab_tx")
                    with col_label:
                        if matched_labels:
                            lbl_cols = st.columns(min(3, max(1, len(matched_labels))))
                            for l_idx, lbl_item in enumerate(matched_labels):
                                with lbl_cols[l_idx % len(lbl_cols)]:
                                    fast_thumb = get_fast_thumb_path(lbl_item["source"])
                                    st.image(fast_thumb, use_container_width=True)
                                    if st.button("🔍 Enlarge", key=f"enl_{tape_num}_{l_idx}", use_container_width=True):
                                        st.session_state.enlarged_label = lbl_item["source"]
                                        st.rerun()
                        else:
                            st.info("No cassette label scan matched this tape.")
                        render_inline_transcript_editor(f"Tape {tape_num:03d}",tape.get("key_conversational_details",""),f"tape_{tape_num}")
                        if False:
                            st.caption(
                                "Moves the original MP3(s) and transcript/summary JSONs into Removed_From_Museum in native format "
                                "and removes Tape {0:03d} from the active catalog and search index.".format(tape_num)
                            )
                            t_mv_reason = st.text_input(
                                "Plain-English reason (optional):",
                                placeholder="e.g., Split Tape 64 & 65 MP3s, or belongs elsewhere",
                                key=f"mv_tape_reason_{tape_num}",
                            )
                            t_mv_labels = st.checkbox(
                                "Also move cassette label image(s) (leave unchecked if keeping label scan in museum)",
                                value=False,
                                key=f"mv_tape_lbls_{tape_num}",
                            )
                            t_mv_confirm = st.checkbox(
                                f"Yes, move Tape {tape_num:03d} out of the active museum",
                                key=f"mv_tape_chk_{tape_num}",
                            )
                            if st.button(
                                f"📦 Move Tape {tape_num:03d} Out Now",
                                disabled=not t_mv_confirm,
                                key=f"mv_tape_btn_{tape_num}",
                            ):
                                ok_t, msg_t = move_tape_out_of_museum(
                                    tape_num, reason_note=t_mv_reason, include_labels=t_mv_labels
                                )
                                st.cache_data.clear()
                                st.toast(msg_t)
                                st.rerun()

# -------------------------------------------------------------
# TAB 2: PHOTO GALLERY (Decades Only — Uncategorized moved to Letters & Docs)
# -------------------------------------------------------------
elif st.session_state.active_tab == "photos":
    st.header("🖼️ Photo Gallery & Museum Archive")
    decade_groups_map = build_decade_groups_map(classified_photos)
    filtered_groups, all_groups_lookup = build_grouped_records(
        classified_photos,
        filter_decade=st.session_state.selected_decade,
        query=search_query
    )
    render_gallery_or_detail(
        filtered_groups=filtered_groups,
        all_groups_lookup=all_groups_lookup,
        page_state_key="page_num",
        back_button_label="⬆️ Back to Main Gallery",
        empty_msg="No photos found in this decade.",
        show_decades=True,
        item_label="Photo",
        decade_groups_map=decade_groups_map
    )

# -------------------------------------------------------------
# TAB 3: LETTERS & DOCUMENTS (Includes Uncategorized / Unclassified Scans)
# -------------------------------------------------------------
elif st.session_state.active_tab == "docs":
    st.header("📄 Letters, Transcripts & Historical Documents")
    filtered_doc_groups, all_doc_groups_lookup = build_grouped_records(
        doc_photos,
        filter_decade=None,
        query=search_query
    )
    render_gallery_or_detail(
        filtered_groups=filtered_doc_groups,
        all_groups_lookup=all_doc_groups_lookup,
        page_state_key="docs_page_num",
        back_button_label="⬆️ Back to Letters & Docs",
        empty_msg="No documents, letters, or unclassified scans found.",
        show_decades=False,
        item_label="Document"
    )

# REMARK: v8.91 - Drive sync batch button + accurate pending counter + opt-in OCR in Update Everything.

# -------------------------------------------------------------
# TAB 4: VIDEOS (Dedicated folder: C:\stump_family_museum\Videos)
# -------------------------------------------------------------
elif st.session_state.active_tab == "videos":
    st.header("🎬 Videos")
    all_videos = scan_all_video_files()
    if search_query:
        all_videos = [
            vp for vp in all_videos
            if search_query in os.path.basename(vp).lower()
            or search_query in os.path.basename(os.path.dirname(vp)).lower()
        ]
    if not all_videos:
        if search_query:
            st.info(f"No videos matched '{search_query}'.")
        else:
            st.info("No videos found yet. Drop `.mp4` (or `.mov` / `.webm`) files into `C:\\stump_family_museum\\Videos\\` and refresh to watch them here.")
    else:
        st.caption(f"Showing {len(all_videos)} video{'s' if len(all_videos) != 1 else ''} from `Videos/`")
        for v_idx, v_path in enumerate(all_videos):
            v_name = os.path.basename(v_path)
            v_title = os.path.splitext(v_name)[0].replace("_", " ").replace("-", " ").strip()
            with st.expander(f"🎬 {v_title}", expanded=(len(all_videos) == 1)):
                st.video(v_path)
                st.caption(f"File: `{v_name}`")

