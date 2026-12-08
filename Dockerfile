FROM python:3.13-slim-trixie

# ffmpeg aus Debian (libx264, libx265, SVT-AV1, VAAPI, QSV, NVENC),
# VAAPI-Treiber für Intel und AMD, gosu für den Wechsel auf PUID/PGID
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ffmpeg intel-media-va-driver mesa-va-drivers vainfo gosu tzdata \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY avc ./avc
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

ENV AVC_DATA_DIR=/config \
    AVC_LIBRARY_PATHS=/library \
    AVC_PORT=8080 \
    PUID=1000 \
    PGID=1000 \
    TZ=Europe/Berlin \
    PYTHONUNBUFFERED=1

VOLUME ["/config"]
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"AVC_PORT\"]}/api/status', timeout=4)"

ENTRYPOINT ["/entrypoint.sh"]
CMD ["python", "-m", "avc.main"]
