import base64
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import time
import uuid
import zipfile
from pathlib import Path
from typing import List, Optional, Tuple

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from starlette.background import BackgroundTask

JWT_SECRET = os.getenv("JWT_SECRET", "").strip()
ENABLE_DOCS = os.getenv("ENABLE_DOCS", "false").lower() == "true"
MAX_FILE_MB = int(os.getenv("MAX_FILE_MB", "150"))
MAX_COMPRESS_MB = int(os.getenv("MAX_COMPRESS_MB", "60"))
MAX_SEGMENTS = int(os.getenv("MAX_SEGMENTS", "50"))
FFMPEG_TIMEOUT_SEC = int(os.getenv("FFMPEG_TIMEOUT_SEC", "600"))
BASE_TEMP_DIR = Path(os.getenv("BASE_TEMP_DIR", "/tmp/vouy_video_edit"))
BASE_TEMP_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(
    title="Vô Úy Video Cloud Tools API",
    version="2.0.0",
    docs_url="/docs" if ENABLE_DOCS else None,
    redoc_url="/redoc" if ENABLE_DOCS else None,
    openapi_url="/openapi.json" if ENABLE_DOCS else None,
)

# 1. KHÓA CORS CHẶT VỀ DOMAIN VÔ ÚY (KHÔNG DÙNG * + allow_credentials=True)
allowed_origins_env = os.getenv("ALLOWED_ORIGINS", "https://vouy.io.vn,https://www.vouy.io.vn").strip()
allowed_origins = [o.strip() for o in allowed_origins_env.split(",") if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
    expose_headers=["Content-Disposition"],
)


# 2. XÁC THỰC JWT HS256 (FAIL-CLOSED, DÙNG CHUNG JWT_SECRET VỚI NETLIFY)
def _b64url_decode(data: str) -> bytes:
    padding = "=" * ((4 - len(data) % 4) % 4)
    return base64.urlsafe_b64decode(data + padding)


def verify_vouy_jwt(authorization: str = Header(default="")) -> dict:
    if not JWT_SECRET or len(JWT_SECRET) < 16:
        raise HTTPException(
            status_code=500,
            detail="Thiếu cấu hình biến môi trường JWT_SECRET (>= 16 ký tự) trên Render.",
        )

    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Thiếu token xác thực (Authorization Bearer).")

    token = authorization[7:].strip()
    parts = token.split(".")
    if len(parts) != 3:
        raise HTTPException(status_code=401, detail="Định dạng token không hợp lệ.")

    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
        if header.get("alg") != "HS256":
            raise HTTPException(status_code=401, detail="Thuật toán JWT không hợp lệ.")

        expected_sig = hmac.new(
            JWT_SECRET.encode("utf-8"),
            f"{header_b64}.{payload_b64}".encode("utf-8"),
            hashlib.sha256,
        ).digest()
        provided_sig = _b64url_decode(sig_b64)

        if not hmac.compare_digest(expected_sig, provided_sig):
            raise HTTPException(status_code=401, detail="Chữ ký token không hợp lệ.")

        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        if payload.get("exp") and time.time() >= float(payload["exp"]):
            raise HTTPException(status_code=401, detail="Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.")

        return payload
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=401, detail="Không thể xác thực token.")


# 3. TIỆN ÍCH AN TOÀN FILE & DỌN DẸP THƯ MỤC TẠM
ALLOWED_MEDIA_EXTS = {
    ".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".ts",
    ".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".wma",
}


def _safe_ext(filename: Optional[str], default: str = ".mp4") -> str:
    if not filename:
        return default
    ext = Path(filename).suffix.lower()
    return ext if ext in ALLOWED_MEDIA_EXTS else default


def _safe_download_base(filename: Optional[str], fallback: str = "vouy_media") -> str:
    stem = Path(filename or fallback).stem
    cleaned = re.sub(r"[^\w\s-]", "", stem).strip().replace(" ", "_")[:60]
    return cleaned or fallback


def cleanup_stale_dirs(ttl_seconds: int = 1800) -> None:
    now = time.time()
    if not BASE_TEMP_DIR.exists():
        return
    for child in BASE_TEMP_DIR.iterdir():
        if child.is_dir():
            try:
                if now - child.stat().st_mtime > ttl_seconds:
                    shutil.rmtree(child, ignore_errors=True)
            except OSError:
                pass


def create_work_dir() -> Path:
    cleanup_stale_dirs()
    work_dir = BASE_TEMP_DIR / uuid.uuid4().hex
    work_dir.mkdir(parents=True, exist_ok=True)
    return work_dir


async def save_upload_limited(upload: UploadFile, dest: Path, max_mb: int) -> int:
    max_bytes = max_mb * 1024 * 1024
    written = 0
    with dest.open("wb") as f:
        while True:
            chunk = await upload.read(1024 * 1024)
            if not chunk:
                break
            written += len(chunk)
            if written > max_bytes:
                dest.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=413,
                    detail=f"File vượt quá giới hạn cho phép ({max_mb}MB).",
                )
            f.write(chunk)
    if written < 1024:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="File tải lên bị rỗng hoặc không hợp lệ.")
    return written


def get_duration(input_path: Path) -> float:
    cmd = [
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(input_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if res.returncode != 0:
        raise HTTPException(status_code=400, detail="Không đọc được file media. Hãy kiểm tra định dạng.")
    try:
        dur = float(res.stdout.strip())
    except ValueError:
        raise HTTPException(status_code=400, detail="Không xác định được thời lượng file.")
    if dur <= 0:
        raise HTTPException(status_code=400, detail="Thời lượng file không hợp lệ.")
    return dur


def process_split_logic(split_mode: str, value: float, duration: float) -> List[Tuple[float, float]]:
    if split_mode not in {"parts", "time"}:
        raise HTTPException(status_code=400, detail="Chế độ cắt không hợp lệ (chỉ chấp nhận 'parts' hoặc 'time').")

    segments: List[Tuple[float, float]] = []
    if split_mode == "parts":
        num_parts = int(value)
        if num_parts < 2 or num_parts > MAX_SEGMENTS:
            raise HTTPException(status_code=400, detail=f"Số phần cắt phải từ 2 đến {MAX_SEGMENTS}.")
        part_dur = duration / num_parts
        for i in range(num_parts):
            segments.append((i * part_dur, part_dur))
    else:
        if value < 0.05 or value > 600:
            raise HTTPException(status_code=400, detail="Thời lượng mỗi đoạn phải từ 0.05 đến 600 phút.")
        part_dur = float(value) * 60.0
        est_segments = int(duration / part_dur) + 1
        if est_segments > MAX_SEGMENTS:
            raise HTTPException(
                status_code=400,
                detail=f"Số đoạn cắt vượt quá giới hạn tối đa ({MAX_SEGMENTS} đoạn). Hãy tăng số phút mỗi đoạn.",
            )
        current = 0.0
        while current < duration and len(segments) < MAX_SEGMENTS:
            dur = part_dur if (current + part_dur <= duration) else (duration - current)
            if dur > 0.05:
                segments.append((current, dur))
            current += part_dur

    return segments


def create_zip(source_dir: Path, zip_path: Path) -> None:
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zipf:
        for root, _, files in os.walk(source_dir):
            for fname in sorted(files):
                zipf.write(os.path.join(root, fname), fname)


# --- CÁC ENDPOINT API ---

@app.get("/")
@app.get("/health")
def read_root():
    return {"status": "ok", "service": "Vô Úy Video Cloud Tools API (Hardened)"}


# 1. CẮT VIDEO
@app.post("/cut-video")
async def cut_video(
    user: dict = Depends(verify_vouy_jwt),
    file: UploadFile = File(...),
    split_mode: str = Form(...),
    value: float = Form(...),
):
    work_dir = create_work_dir()
    input_path = work_dir / f"input{_safe_ext(file.filename, '.mp4')}"
    output_dir = work_dir / "output"
    output_dir.mkdir(parents=True, exist_ok=True)

    try:
        await save_upload_limited(file, input_path, MAX_FILE_MB)
        duration = get_duration(input_path)
        segments = process_split_logic(split_mode, value, duration)

        for idx, (start, dur) in enumerate(segments):
            out_name = output_dir / f"video_part_{idx + 1:02d}.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-y", "-loglevel", "error",
                    "-ss", f"{start:.3f}", "-i", str(input_path),
                    "-t", f"{dur:.3f}", "-c", "copy", str(out_name),
                ],
                check=True,
                timeout=FFMPEG_TIMEOUT_SEC,
            )

        zip_path = work_dir / "video_cut.zip"
        create_zip(output_dir, zip_path)
        return FileResponse(
            str(zip_path),
            filename=f"{_safe_download_base(file.filename, 'video')}_cut.zip",
            media_type="application/zip",
            background=BackgroundTask(shutil.rmtree, work_dir, ignore_errors=True),
        )
    except HTTPException:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise
    except subprocess.TimeoutExpired:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise HTTPException(status_code=504, detail="Xử lý quá thời gian cho phép.")
    except Exception as e:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail=f"Lỗi xử lý cắt video: {e}")


# 2. CHUYỂN VIDEO SANG MP3
@app.post("/convert-mp3")
async def convert_mp3(
    user: dict = Depends(verify_vouy_jwt),
    file: UploadFile = File(...),
):
    work_dir = create_work_dir()
    input_path = work_dir / f"input{_safe_ext(file.filename, '.mp4')}"
    output_path = work_dir / "output.mp3"

    try:
        await save_upload_limited(file, input_path, MAX_FILE_MB)
        subprocess.run(
            [
                "ffmpeg", "-nostdin", "-y", "-loglevel", "error",
                "-i", str(input_path), "-vn", "-ab", "192k",
                "-map_metadata", "0", str(output_path),
            ],
            check=True,
            timeout=FFMPEG_TIMEOUT_SEC,
        )

        return FileResponse(
            str(output_path),
            filename=f"{_safe_download_base(file.filename, 'audio')}.mp3",
            media_type="audio/mpeg",
            background=BackgroundTask(shutil.rmtree, work_dir, ignore_errors=True),
        )
    except HTTPException:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise
    except subprocess.TimeoutExpired:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise HTTPException(status_code=504, detail="Xử lý quá thời gian cho phép.")
    except Exception as e:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail=f"Lỗi tách MP3: {e}")


# 3. CẮT FILE MP3 (AUDIO)
@app.post("/cut-audio")
async def cut_audio(
    user: dict = Depends(verify_vouy_jwt),
    file: UploadFile = File(...),
    split_mode: str = Form(...),
    value: float = Form(...),
):
    work_dir = create_work_dir()
    input_path = work_dir / f"input{_safe_ext(file.filename, '.mp3')}"
    output_dir = work_dir / "output"
    output_dir.mkdir(parents=True, exist_ok=True)

    try:
        await save_upload_limited(file, input_path, MAX_FILE_MB)
        duration = get_duration(input_path)
        segments = process_split_logic(split_mode, value, duration)

        for idx, (start, dur) in enumerate(segments):
            out_name = output_dir / f"audio_part_{idx + 1:02d}.mp3"
            subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-y", "-loglevel", "error",
                    "-ss", f"{start:.3f}", "-i", str(input_path),
                    "-t", f"{dur:.3f}", "-c", "copy", str(out_name),
                ],
                check=True,
                timeout=FFMPEG_TIMEOUT_SEC,
            )

        zip_path = work_dir / "audio_cut.zip"
        create_zip(output_dir, zip_path)
        return FileResponse(
            str(zip_path),
            filename=f"{_safe_download_base(file.filename, 'audio')}_cut.zip",
            media_type="application/zip",
            background=BackgroundTask(shutil.rmtree, work_dir, ignore_errors=True),
        )
    except HTTPException:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise
    except subprocess.TimeoutExpired:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise HTTPException(status_code=504, detail="Xử lý quá thời gian cho phép.")
    except Exception as e:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail=f"Lỗi cắt audio: {e}")


# 4. NÉN VIDEO 720P (H.264)
@app.post("/compress-720p")
async def compress_video_720p(
    user: dict = Depends(verify_vouy_jwt),
    file: UploadFile = File(...),
):
    work_dir = create_work_dir()
    input_path = work_dir / f"input{_safe_ext(file.filename, '.mp4')}"
    output_path = work_dir / "output_720p.mp4"
    final_download_name = f"{_safe_download_base(file.filename, 'video')}_720p.mp4"

    try:
        await save_upload_limited(file, input_path, MAX_COMPRESS_MB)

        probe_process = subprocess.run(
            ["ffprobe", "-v", "error", str(input_path)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if probe_process.returncode != 0:
            raise HTTPException(status_code=400, detail="File video bị hỏng hoặc sai định dạng.")

        cmd = [
            "ffmpeg",
            "-nostdin",
            "-y",
            "-err_detect", "ignore_err",
            "-ignore_unknown",
            "-fflags", "+genpts+discardcorrupt",
            "-i", str(input_path),
            "-vf", "scale=-2:720",
            "-c:v", "libx264",
            "-threads", "2",
            "-preset", "veryfast",
            "-crf", "28",
            "-af", "aformat=channel_layouts=stereo",
            "-c:a", "aac",
            "-b:a", "128k",
            "-ac", "2",
            "-ar", "44100",
            "-max_muxing_queue_size", "4096",
            str(output_path),
        ]

        subprocess.run(cmd, capture_output=True, text=True, timeout=FFMPEG_TIMEOUT_SEC)

        if not output_path.exists() or output_path.stat().st_size < 1024:
            raise HTTPException(status_code=500, detail="File gốc bị hỏng quá nặng, không thể khôi phục.")

        return FileResponse(
            str(output_path),
            filename=final_download_name,
            media_type="video/mp4",
            background=BackgroundTask(shutil.rmtree, work_dir, ignore_errors=True),
        )
    except HTTPException:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise
    except subprocess.TimeoutExpired:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise HTTPException(status_code=504, detail="Nén video vượt thời gian tối đa cho phép.")
    except Exception as e:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail=f"Lỗi nén video: {e}")


@app.exception_handler(Exception)
async def global_exception_handler(request, exc):
    return JSONResponse(status_code=500, content={"error": str(exc)})
