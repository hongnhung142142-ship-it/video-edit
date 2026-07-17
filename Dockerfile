# Giai đoạn 1: Lấy FFmpeg bản tĩnh (Static Build) xịn nhất (Version 6.1 - Ổn định nhất hiện nay)
FROM mwader/static-ffmpeg:6.1 AS ffmpeg_image

# Giai đoạn 2: Build môi trường Python
FROM python:3.9-slim

# Copy FFmpeg xịn từ Giai đoạn 1 sang
COPY --from=ffmpeg_image /ffmpeg /usr/local/bin/
COPY --from=ffmpeg_image /ffprobe /usr/local/bin/

# Thiết lập thư mục làm việc
WORKDIR /app

# Tạo user (UID 1000)
RUN useradd -m -u 1000 user

# Tạo thư mục tạm và cấp quyền
RUN mkdir -p /app/temp_uploads && \
    mkdir -p /tmp && \
    chown -R user:user /app && \
    chmod 777 /tmp

# Chuyển sang user thường
USER user
ENV PATH="/home/user/.local/bin:$PATH"

# Copy file và cài thư viện
COPY --chown=user requirements.txt requirements.txt
RUN pip install --no-cache-dir --upgrade -r requirements.txt

# Copy code
COPY --chown=user . .

# Chạy server
CMD sh -c "uvicorn main:app --host 0.0.0.0 --port ${PORT:-10000}"