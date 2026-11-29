import base64
import ipaddress
import os
import re
import json
import math
import threading
import shutil
import socket
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlparse, urlunparse
from uuid import uuid4

import requests
from fastapi import BackgroundTasks, Depends, FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, HttpUrl

from app.wallet import router as wallet_router, init_wallet_db, charge_minutes, current_user_id, refund_job, run_with_session
from app.billing import router as billing_router
from app.auto_dub import process_video, _media_duration

app = FastAPI(title="DUB LAJ API", version="0.5.0")
app.include_router(wallet_router)
app.include_router(billing_router)


@app.on_event("startup")
def startup():
    init_wallet_db()


configured_origins = os.getenv("CORS_ORIGINS", "")
allowed_origins = ["http://localhost:3000"] + [item.strip() for item in configured_origins.split(",") if item.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_origin_regex=r"https://.*\.vercel\.app",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

UPLOAD_DIR = Path(__file__).resolve().parent.parent / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
JOBS = {}
JOBS_LOCK = threading.RLock()
JOB_META_DIR = UPLOAD_DIR / "_jobs"
JOB_META_DIR.mkdir(parents=True, exist_ok=True)

def _save_job(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return
        target = JOB_META_DIR / (job_id + ".json")
        temporary = JOB_META_DIR / (job_id + ".tmp")
        temporary.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
        temporary.replace(target)

def _load_jobs():
    with JOBS_LOCK:
        for metadata in JOB_META_DIR.glob("*.json"):
            try:
                job = json.loads(metadata.read_text(encoding="utf-8"))
                if job.get("id"):
                    JOBS[job["id"]] = job
            except Exception:
                continue

@app.on_event("startup")
def restore_jobs():
    _load_jobs()

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
MAX_VIDEO_BYTES = int(os.getenv("MAX_VIDEO_BYTES", str(2 * 1024 * 1024 * 1024)))
REDIRECT_LIMIT = 5
VIDEO_MIME_TYPES = {"video/mp4", "video/quicktime", "video/x-matroska", "video/webm", "video/x-msvideo", "application/octet-stream"}


class UrlJobRequest(BaseModel):
    url: HttpUrl


def update_job(job_id, stage, progress, message):
    with JOBS_LOCK:
        if job_id in JOBS:
            JOBS[job_id].update({"stage": stage, "progress": progress, "message": message})
            _save_job(job_id)


def run_auto_dub(job_id, video_path, folder):
    try:
        output, details = process_video(
            video_path, folder,
            lambda stage, progress, message: update_job(job_id, stage, progress, message)
        )
        with JOBS_LOCK:
            JOBS[job_id].update({
                "status": "completed", "stage": "completed", "progress": 100,
                "message": "Otomatik Türkçe dublaj tamamlandı.",
                "download_url": f"/api/jobs/{job_id}/download",
                "filename": output.name, "output_path": str(output.resolve()), **details
            })
            _save_job(job_id)
    except Exception as exc:
        refunded = False
        user_id = JOBS.get(job_id, {}).get("user_id")
        if user_id:
            try:
                refunded = run_with_session(refund_job, user_id, job_id)
            except Exception:
                refunded = False
        with JOBS_LOCK:
            JOBS[job_id].update({
                "status": "failed", "stage": "failed", "progress": 0,
                "message": str(exc)[:1200], "refunded": refunded
            })
            _save_job(job_id)


def _is_public_host(hostname):
    try:
        records = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return False
    if not records:
        return False
    for record in records:
        address = ipaddress.ip_address(record[4][0].split("%")[0])
        if not address.is_global:
            return False
    return True


def _validate_remote_url(url):
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Yalnızca geçerli HTTP/HTTPS video bağlantıları desteklenir.")
    if parsed.username or parsed.password:
        raise ValueError("Kullanıcı adı veya parola içeren bağlantılar kabul edilmiyor.")
    host = parsed.hostname.lower()
    if host in ("localhost",) or host.endswith((".local", ".internal")) or not _is_public_host(host):
        raise ValueError("Bu bağlantının sunucu tarafından güvenli biçimde alınmasına izin verilmiyor.")
    return parsed


def _youtube_video_id(url):
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host in ("youtu.be", "www.youtu.be"):
        return parsed.path.strip("/").split("/")[0]
    if host.endswith("youtube.com"):
        if parsed.path == "/watch":
            return parse_qs(parsed.query).get("v", [""])[0]
        match = re.match(r"^/(?:embed|shorts|live)/([^/?]+)", parsed.path)
        return match.group(1) if match else ""
    return ""


def _resolve_source_url(url):
    parsed = _validate_remote_url(url)
    host = (parsed.hostname or "").lower()

    if host.endswith("youtube.com") or host in ("youtu.be", "www.youtu.be"):
        raise ValueError("YOUTUBE_UPLOAD_REQUIRED")

    # Public Dropbox shared links: ask Dropbox to return the file, not its preview page.
    if host.endswith("dropbox.com") and "dropbox.com" not in host.replace("www.dropbox.com", "dropbox.com"):
        raise ValueError("Geçersiz Dropbox adresi.")
    if host in ("www.dropbox.com", "dropbox.com", "dl.dropboxusercontent.com"):
        query = parse_qs(parsed.query)
        query.pop("dl", None)
        query["dl"] = ["1"]
        url = urlunparse(parsed._replace(query=urlencode(query, doseq=True)))
        return url, "Dropbox"

    # Public Google Drive file links. Private files require OAuth and are not guessed.
    if host in ("drive.google.com", "docs.google.com"):
        match = re.search(r"/file/d/([A-Za-z0-9_-]+)", parsed.path)
        file_id = match.group(1) if match else parse_qs(parsed.query).get("id", [""])[0]
        if not file_id:
            raise ValueError("Google Drive dosya bağlantısındaki dosya kimliği bulunamadı.")
        return "https://drive.usercontent.google.com/download?" + urlencode({"id": file_id, "export": "download", "confirm": "t"}), "Google Drive"

    # OneDrive/SharePoint share links use the documented shares resource form.
    if host in ("1drv.ms", "onedrive.live.com", "www.onedrive.com", "sharepoint.com") or host.endswith(".sharepoint.com"):
        encoded = base64.urlsafe_b64encode(url.encode("utf-8")).decode("ascii").rstrip("=")
        return "https://api.onedrive.com/v1.0/shares/u!" + encoded + "/root/content", "OneDrive"

    return url, "Doğrudan video bağlantısı"


def _download_remote_video(source_url, destination):
    current_url = source_url
    session = requests.Session()
    session.headers.update({"User-Agent": "DUB-LAJ/1.0 video-import"})
    response = None
    for _ in range(REDIRECT_LIMIT + 1):
        _validate_remote_url(current_url)
        response = session.get(current_url, stream=True, timeout=(15, 90), allow_redirects=False)
        if response.is_redirect or response.is_permanent_redirect:
            location = response.headers.get("Location")
            response.close()
            if not location:
                raise ValueError("Video kaynağı geçersiz yönlendirme döndürdü.")
            from urllib.parse import urljoin
            current_url = urljoin(current_url, location)
            continue
        break
    else:
        raise ValueError("Video kaynağı çok fazla yönlendirme yaptı.")

    if response is None:
        raise ValueError("Video kaynağına ulaşılamadı.")
    with response:
        if response.status_code >= 400:
            raise ValueError(f"Video kaynağı dosyayı vermedi (HTTP {response.status_code}). Bağlantı herkese açık olmayabilir.")
        content_type = response.headers.get("Content-Type", "").split(";")[0].lower()
        final_path = urlparse(current_url).path.lower()
        suffix = Path(final_path).suffix.lower()
        if suffix not in VIDEO_EXTENSIONS and content_type not in VIDEO_MIME_TYPES:
            raise ValueError("Bu bağlantı doğrudan video dosyası vermiyor. Paylaşım erişimini aç veya video dosyasını yükle.")
        length = int(response.headers.get("Content-Length", "0") or 0)
        if length > MAX_VIDEO_BYTES:
            raise ValueError("Video 2 GB sınırını aşıyor.")
        total = 0
        with destination.open("wb") as output:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_VIDEO_BYTES:
                    raise ValueError("Video 2 GB sınırını aşıyor.")
                output.write(chunk)
        if total == 0:
            raise ValueError("Video kaynağı boş dosya döndürdü.")
        if suffix not in VIDEO_EXTENSIONS:
            suffix = ".mp4" if content_type == "video/mp4" else ".mov" if content_type == "video/quicktime" else ".mkv" if content_type == "video/x-matroska" else ".webm" if content_type == "video/webm" else ".mp4"
        return suffix


def _charge_for_video(job_id, video_path, folder, user_id):
    """Charge whole minutes (rounded up) before processing; delete the upload if it fails."""
    try:
        minutes = max(1, math.ceil(_media_duration(video_path) / 60))
        charge = run_with_session(charge_minutes, user_id, minutes, job_id)
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return minutes, charge


def _create_job(job_id, video_path, folder, background_tasks, user_id):
    minutes, charge = _charge_for_video(job_id, video_path, folder, user_id)
    with JOBS_LOCK:
        JOBS[job_id] = {
            "id": job_id, "user_id": user_id, "status": "processing", "stage": "queued", "progress": 2,
            "charged_minutes": minutes, "free_minutes": charge.get("free_minutes"), "paid_minutes": charge.get("paid_minutes"),
            "message": "Video alındı. Konuşmalar otomatik algılanacak, çevrilecek ve dublajlanacak."
        }
        _save_job(job_id)
    background_tasks.add_task(run_auto_dub, job_id, video_path, folder)
    return JOBS[job_id]


@app.get("/health")
def health():
    return {"ok": True, "service": "DUB LAJ API",
            "ffmpeg": shutil.which("ffmpeg") is not None,
            "auto_dubbing": True, "url_import": True}


@app.get("/api/pipeline")
def pipeline():
    return {
        "stages": ["source detection", "authorized video retrieval", "automatic speech recognition",
                   "language detection", "Turkish translation", "Turkish voice generation",
                   "timed audio mixing", "MP4 export"],
        "engine": "faster-whisper + LibreTranslate + Pocket TTS Turkish",
        "automatic_transcription": True,
        "url_import": ["direct video URLs", "public Dropbox links", "public Google Drive links", "public OneDrive links"],
        "youtube": "official player preview; user-provided authorized video file required",
        "speaker_separation": False
    }


@app.post("/api/jobs/from-url")
def create_job_from_url(payload: UrlJobRequest, background_tasks: BackgroundTasks, user_id: str = Depends(current_user_id)):
    original_url = str(payload.url)
    try:
        source_url, source_name = _resolve_source_url(original_url)
        job_id = str(uuid4())
        folder = UPLOAD_DIR / job_id
        folder.mkdir(parents=True, exist_ok=False)
        try:
            suffix = _download_remote_video(source_url, folder / "source.download")
            video_path = folder / ("source" + suffix)
            (folder / "source.download").replace(video_path)
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        job = _create_job(job_id, video_path, folder, background_tasks, user_id)
        job["source"] = source_name
        job["message"] = f"{source_name} bağlantısından video alındı. Otomatik dublaj başlıyor."
        return job
    except ValueError as exc:
        if str(exc) == "YOUTUBE_UPLOAD_REQUIRED":
            raise HTTPException(422, {
                "code": "YOUTUBE_UPLOAD_REQUIRED",
                "message": "YouTube bağlantısı ön izlemede açılabilir; YouTube'dan video dosyası otomatik alınamaz. Dublaj için kullanım hakkına sahip olduğun video dosyasını yükle."
            })
        raise HTTPException(422, str(exc))
    except requests.RequestException:
        raise HTTPException(422, "Video bağlantısına ulaşılamadı. Paylaşım iznini 'bağlantıya sahip herkes görüntüleyebilir' olarak ayarla veya dosyayı yükle.")


@app.post("/api/jobs/auto")
async def upload_for_auto_dub(background_tasks: BackgroundTasks, file: UploadFile = File(...), user_id: str = Depends(current_user_id)):
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in VIDEO_EXTENSIONS:
        raise HTTPException(400, "Desteklenmeyen video formatı.")
    job_id = str(uuid4())
    folder = UPLOAD_DIR / job_id
    folder.mkdir(parents=True, exist_ok=False)
    video_path = folder / f"source{suffix}"
    size = 0
    try:
        with video_path.open("wb") as output:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_VIDEO_BYTES:
                    raise HTTPException(413, "Video en fazla 2 GB olabilir.")
                output.write(chunk)
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    finally:
        await file.close()
    return _create_job(job_id, video_path, folder, background_tasks, user_id)


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is None:
            metadata = JOB_META_DIR / (job_id + ".json")
            if metadata.is_file():
                try:
                    job = json.loads(metadata.read_text(encoding="utf-8"))
                    JOBS[job_id] = job
                except Exception:
                    job = None
        if job is None:
            raise HTTPException(404, "İş kaydı bulunamadı.")
        return job


@app.get("/api/jobs/{job_id}/download")
def download_dub(job_id: str):
    job = JOBS.get(job_id)
    if job is None:
        metadata = JOB_META_DIR / (job_id + ".json")
        if metadata.is_file():
            try:
                job = json.loads(metadata.read_text(encoding="utf-8"))
                JOBS[job_id] = job
            except Exception:
                job = None
    if not job or job.get("status") != "completed":
        raise HTTPException(409, "Dublaj henüz hazır değil.")
    output_path = Path(job.get("output_path") or (UPLOAD_DIR / job_id / "dub-laj-turkce.mp4"))
    if not output_path.is_file():
        folder = UPLOAD_DIR / job_id
        found = list(folder.glob("*.mp4")) if folder.is_dir() else []
        if len(found) == 1:
            output_path = found[0]
        else:
            raise HTTPException(404, "Dublaj tamamlandı olarak işaretlendi ancak MP4 dosyası depolamada bulunamadı. Sunucu logları kontrol edilmeli.")
    return FileResponse(output_path, media_type="video/mp4", filename="dub-laj-turkce.mp4")


@app.get("/api/jobs/{job_id}/preview")
def preview_dub(job_id: str):
    job = JOBS.get(job_id)
    if job is None:
        metadata = JOB_META_DIR / (job_id + ".json")
        if metadata.is_file():
            try:
                job = json.loads(metadata.read_text(encoding="utf-8"))
                JOBS[job_id] = job
            except Exception:
                job = None
    if not job or job.get("status") != "completed":
        raise HTTPException(409, "Önizleme henüz hazır değil.")
    output_path = Path(job.get("output_path") or (UPLOAD_DIR / job_id / "dub-laj-turkce.mp4"))
    if not output_path.is_file():
        folder = UPLOAD_DIR / job_id
        found = list(folder.glob("*.mp4")) if folder.is_dir() else []
        if len(found) == 1:
            output_path = found[0]
        else:
            raise HTTPException(404, "Dublaj tamamlandı olarak işaretlendi ancak MP4 önizleme dosyası depolamada bulunamadı.")
    return FileResponse(output_path, media_type="video/mp4", headers={"Content-Disposition": "inline"})
