import os
import shutil
import zipfile
import subprocess
from fastapi import FastAPI, UploadFile, File, Form
from fastapi.responses import FileResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
import uuid

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

BASE_TEMP_DIR = "/tmp/temp_uploads"

# --- HÀM HỖ TRỢ (HELPER) ---

def get_duration(input_path):
    cmd = [
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", input_path
    ]
    return float(subprocess.check_output(cmd).decode().strip())

def process_split_logic(input_path, output_dir, split_mode, value, duration):
    segments = []
    if split_mode == "parts":
        num_parts = int(value)
        part_dur = duration / num_parts
        for i in range(num_parts):
            segments.append((i * part_dur, part_dur))
    else: # time
        part_dur = float(value) * 60
        current = 0
        while current < duration:
            dur = part_dur if (current + part_dur <= duration) else (duration - current)
            segments.append((current, dur))
            current += part_dur
    return segments

def create_zip(source_dir, zip_path):
    with zipfile.ZipFile(zip_path, 'w') as zipf:
        for root, _, files in os.walk(source_dir):
            for file in files:
                zipf.write(os.path.join(root, file), file)

# --- CÁC ENDPOINT API ---

@app.get("/")
def read_root():
    return {"status": "Multi-Media Tool API is running!"}

# 1. CẮT VIDEO
@app.post("/cut-video")
async def cut_video(file: UploadFile = File(...), split_mode: str = Form(...), value: float = Form(...)):
    req_id = str(uuid.uuid4())
    work_dir = os.path.join(BASE_TEMP_DIR, req_id)
    os.makedirs(work_dir, exist_ok=True)
    
    input_path = os.path.join(work_dir, f"input_{file.filename}")
    output_dir = os.path.join(work_dir, "output")
    os.makedirs(output_dir, exist_ok=True)

    try:
        with open(input_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)

        duration = get_duration(input_path)
        segments = process_split_logic(input_path, output_dir, split_mode, value, duration)

        for idx, (start, dur) in enumerate(segments):
            out_name = os.path.join(output_dir, f"video_part_{idx+1}.mp4")
            subprocess.run(["ffmpeg", "-ss", str(start), "-i", input_path, "-t", str(dur), "-c", "copy", "-y", out_name], check=True)

        zip_path = os.path.join(work_dir, "video_cut.zip")
        create_zip(output_dir, zip_path)
        return FileResponse(zip_path, filename="video_cut.zip", media_type="application/zip")
    except Exception as e:
        return {"error": str(e)}

# 2. CHUYỂN VIDEO SANG MP3
@app.post("/convert-mp3")
async def convert_mp3(file: UploadFile = File(...)):
    req_id = str(uuid.uuid4())
    work_dir = os.path.join(BASE_TEMP_DIR, req_id)
    os.makedirs(work_dir, exist_ok=True)
    
    input_path = os.path.join(work_dir, f"input_{file.filename}")
    output_path = os.path.join(work_dir, f"{os.path.splitext(file.filename)[0]}.mp3")

    try:
        with open(input_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)

        subprocess.run(["ffmpeg", "-i", input_path, "-vn", "-ab", "192k", "-map_metadata", "0", "-y", output_path], check=True)

        return FileResponse(output_path, filename=os.path.basename(output_path), media_type="audio/mpeg")
    except Exception as e:
        return {"error": str(e)}

# 3. CẮT FILE MP3 (AUDIO)
@app.post("/cut-audio")
async def cut_audio(file: UploadFile = File(...), split_mode: str = Form(...), value: float = Form(...)):
    req_id = str(uuid.uuid4())
    work_dir = os.path.join(BASE_TEMP_DIR, req_id)
    os.makedirs(work_dir, exist_ok=True)
    
    input_path = os.path.join(work_dir, f"input_{file.filename}")
    output_dir = os.path.join(work_dir, "output")
    os.makedirs(output_dir, exist_ok=True)

    try:
        with open(input_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)

        duration = get_duration(input_path)
        segments = process_split_logic(input_path, output_dir, split_mode, value, duration)

        for idx, (start, dur) in enumerate(segments):
            out_name = os.path.join(output_dir, f"audio_part_{idx+1}.mp3")
            subprocess.run(["ffmpeg", "-ss", str(start), "-i", input_path, "-t", str(dur), "-c", "copy", "-y", out_name], check=True)

        zip_path = os.path.join(work_dir, "audio_cut.zip")
        create_zip(output_dir, zip_path)
        return FileResponse(zip_path, filename="audio_cut.zip", media_type="application/zip")
    except Exception as e:
        return {"error": str(e)}

# 4. NÉN VIDEO 720P (H.264)
@app.post("/compress-720p")
def compress_video_720p(file: UploadFile = File(...)):
    req_id = str(uuid.uuid4())
    work_dir = os.path.join("/tmp", req_id)
    os.makedirs(work_dir, exist_ok=True)
    
    safe_input_name = "input_video.mp4"
    safe_output_name = "output_video.mp4"
    
    input_path = os.path.join(work_dir, safe_input_name)
    output_path = os.path.join(work_dir, safe_output_name)

    original_name = os.path.splitext(file.filename)[0]
    final_download_name = f"{original_name}_720p.mp4"

    try:
        print(f"DEBUG: [Upload] Bắt đầu nhận file: {file.filename}")
        
        with open(input_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
            
        file_size = os.path.getsize(input_path)
        print(f"DEBUG: [Upload] Hoàn tất. Dung lượng: {file_size / (1024*1024):.2f} MB")
        
        if file_size < 1024:
            return JSONResponse(status_code=400, content={"error": "Lỗi: File tải lên bị rỗng."})

        print("DEBUG: [Check] Đang kiểm tra cấu trúc file...")
        probe_cmd = ["ffprobe", "-v", "error", input_path]
        probe_process = subprocess.run(probe_cmd, capture_output=True, text=True)
        
        if probe_process.returncode != 0:
            print(f"ERROR: File lỗi: {probe_process.stderr}")
            return JSONResponse(status_code=400, content={"error": "Lỗi: File video bị hỏng trong quá trình tải lên. Vui lòng thử lại."})

        print("DEBUG: [Process] Bắt đầu nén (Salvage Mode)...")
        cmd = [
            "ffmpeg", 
            "-nostdin",
            "-y",
            "-err_detect", "ignore_err",
            "-ignore_unknown",
            "-fflags", "+genpts+discardcorrupt",
            "-i", input_path,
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
            output_path
        ]
        
        process = subprocess.run(cmd, capture_output=True, text=True)
        
        if not os.path.exists(output_path) or os.path.getsize(output_path) < 1024:
             print(f"!!! FFMPEG DIED !!!\n{process.stderr}")
             return JSONResponse(status_code=500, content={"error": "Lỗi: File gốc bị hỏng quá nặng, không thể khôi phục."})

        if process.returncode != 0:
            print(f"WARNING: File gốc có lỗi nhưng đã cố gắng khắc phục.\nLog cuối: {process.stderr[-300:]}")
        else:
            print("DEBUG: [Success] Xử lý hoàn hảo.")
        
        return FileResponse(
            output_path, 
            filename=final_download_name, 
            media_type="video/mp4"
        )

    except Exception as e:
        print(f"SYSTEM ERROR: {str(e)}")
        return JSONResponse(status_code=500, content={"error": f"Lỗi hệ thống: {str(e)}"})
    finally:
        file.file.close()