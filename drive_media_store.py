import hashlib
import io
import json
import os
import re
from pathlib import Path
from googleapiclient.http import MediaIoBaseDownload

IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff")
AUDIO_EXTS = (".mp3",)
VIDEO_EXTS = (".mp4", ".mov", ".m4v", ".webm")

EXCLUDED_DIRS = {
    ".cache", "__pycache__", ".git", ".venv", "venv", "backups", "backup",
    "removed_from_museum", "excluded_audio", "faster-whisper-xxl",
    "transcripts", "document_transcripts", "tape_verification_cache", "tape_summaries",
    "app.py versions", "other app files", "scratch",
    "stump ancestors", "ancestors", "ancestor", "stump_ancestors",
    "other families", "unrelated", "quarantine", "staging",
}


def _is_excluded_path(path_str: str) -> bool:
    parts = [p.strip().lower() for p in re.split(r"[\\/]+", str(path_str or "")) if p.strip()]
    return any(part in EXCLUDED_DIRS or part.startswith("ancestor") for part in parts)


def _natural_sort_key(name: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", os.path.basename(name or ""))]


def _assign_decade(subfolder_name: str, file_name: str = "") -> str:
    stem_low = os.path.splitext(file_name or "")[0].lower()
    if stem_low.startswith("adoc") or _is_excluded_path(subfolder_name):
        return "Uncategorized"
    low = (subfolder_name or "").lower()
    if "30" in low or "birth" in low:
        return "Birth – 1930s"
    if "40" in low:
        return "1940s"
    if "50" in low:
        return "1950s"
    if "60" in low:
        return "1960s"
    if "70" in low:
        return "1970s"
    if "80" in low:
        return "1980s & Later"
    return "Uncategorized"


class DriveMediaStore:
    def __init__(self, app_dir: str, cache_dir: str, service_factory):
        self.app_dir = app_dir
        self.cache_dir = cache_dir
        self.service_factory = service_factory
        self._service = None
        self.entries = self._load_manifest()
        self.by_name = {}
        self.by_rel_key = {}
        for item in self.entries:
            name = str(item.get("name") or "")
            if not name:
                continue
            nl = name.lower()
            self.by_name.setdefault(nl, item)
            folder = str(item.get("folder") or "").replace("\\", "/").strip("/").lower()
            rel_key = f"{folder}/{nl}" if folder else nl
            self.by_rel_key[rel_key] = item

    def _load_manifest(self):
        candidates = [
            Path(self.app_dir) / "drive_manifest.json",
            Path(self.cache_dir) / "drive_manifest.json",
        ]
        for cand in candidates:
            if cand.is_file():
                try:
                    data = json.loads(cand.read_text(encoding="utf-8"))
                    if isinstance(data, dict) and isinstance(data.get("files"), list):
                        return data["files"]
                except Exception:
                    pass
        return []

    def available(self) -> bool:
        return bool(self.entries)

    def _get_service(self):
        if self._service is None and callable(self.service_factory):
            self._service = self.service_factory()
        return self._service

    def virtual_path(self, item: dict) -> str:
        rel = str(item.get("path") or item.get("name") or "").replace("/", os.sep)
        return os.path.join(self.app_dir, "drive_media", rel)

    def resolve_entry_from_virtual_path(self, path_str: str):
        if not path_str:
            return None
        norm = str(path_str).replace("\\", "/").lower()
        marker = "/drive_media/"
        if marker in norm:
            rel_key = norm.split(marker, 1)[1].strip("/")
            if rel_key in self.by_rel_key:
                return self.by_rel_key[rel_key]
        base = os.path.basename(norm)
        return self.by_name.get(base)

    def download_to_cache(self, path_str: str):
        item = self.resolve_entry_from_virtual_path(path_str)
        if not item or not item.get("id"):
            return None
        fid = str(item["id"])
        ext = os.path.splitext(str(item.get("name") or ""))[1].lower() or ".bin"
        out_path = os.path.join(self.cache_dir, f"drv_{hashlib.md5(fid.encode('utf-8')).hexdigest()}{ext}")
        if os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
            return out_path
        svc = self._get_service()
        if svc is None:
            return None
        try:
            req = svc.files().get_media(fileId=fid, supportsAllDrives=True)
            buf = io.BytesIO()
            downloader = MediaIoBaseDownload(buf, req, chunksize=1024 * 1024)
            done = False
            while not done:
                _, done = downloader.next_chunk()
            raw = buf.getvalue()
            if not raw:
                return None
            os.makedirs(self.cache_dir, exist_ok=True)
            with open(out_path, "wb") as f:
                f.write(raw)
            return out_path
        except Exception:
            return None

    def read_audio_bytes(self, path_str: str):
        cached = self.download_to_cache(path_str)
        if cached and os.path.isfile(cached):
            try:
                return Path(cached).read_bytes()
            except Exception:
                return None
        return None

    def list_photos(self):
        photos = []
        for item in self.entries:
            name = str(item.get("name") or "")
            folder = str(item.get("folder") or "").replace("\\", "/").strip("/")
            full_rel = str(item.get("path") or name)
            if not name.lower().endswith(IMAGE_EXTS):
                continue
            if _is_excluded_path(full_rel):
                continue
            fl = folder.lower()
            if fl == "labels" or fl.startswith("labels/") or "grandma stump tapes" in fl or fl == "mp3" or fl.startswith("mp3/"):
                continue
            sub_f = folder if folder else "Main Photos Folder"
            if sub_f.lower().startswith("photos/"):
                sub_f = sub_f[7:]
            elif sub_f.lower() == "photos":
                sub_f = "Main Photos Folder"
            photos.append({
                "file_name": name,
                "full_path": self.virtual_path(item),
                "subfolder": sub_f,
                "decade": _assign_decade(sub_f, name),
                "drive_id": item.get("id", ""),
            })
        photos.sort(key=lambda x: _natural_sort_key(x["file_name"]))
        return photos

    def list_audio(self):
        out = []
        seen = set()
        for item in self.entries:
            name = str(item.get("name") or "")
            full_rel = str(item.get("path") or name)
            if not name.lower().endswith(AUDIO_EXTS) or name.lower() == "1981-001.mp3":
                continue
            if _is_excluded_path(full_rel):
                continue
            vp = self.virtual_path(item)
            key = vp.lower()
            if key not in seen:
                seen.add(key)
                out.append(vp)
        out.sort(key=_natural_sort_key)
        return out

    def list_labels(self):
        out = []
        seen = set()
        for item in self.entries:
            name = str(item.get("name") or "")
            folder = str(item.get("folder") or "").replace("\\", "/").strip("/").lower()
            full_rel = str(item.get("path") or name)
            if not name.lower().endswith(IMAGE_EXTS):
                continue
            if _is_excluded_path(full_rel):
                continue
            nl = name.lower().replace("-", " ").replace("_", " ")
            in_label_folder = ("grandma stump tapes" in folder) or (folder == "labels") or folder.endswith("/labels")
            if "g stump" in nl or in_label_folder:
                vp = self.virtual_path(item)
                key = vp.lower()
                if key not in seen:
                    seen.add(key)
                    out.append(vp)
        out.sort(key=_natural_sort_key)
        return out

    def list_videos(self):
        out = []
        seen = set()
        for item in self.entries:
            name = str(item.get("name") or "")
            full_rel = str(item.get("path") or name)
            if not name.lower().endswith(VIDEO_EXTS) or _is_excluded_path(full_rel):
                continue
            vp = self.virtual_path(item)
            key = vp.lower()
            if key not in seen:
                seen.add(key)
                out.append(vp)
        out.sort(key=_natural_sort_key)
        return out