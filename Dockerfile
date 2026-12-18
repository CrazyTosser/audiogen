FROM python:3.11-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends sox libsndfile1 libgomp1 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir torch==2.8.0 torchaudio==2.8.0 --index-url https://download.pytorch.org/whl/cu128
RUN pip install --no-cache-dir qwen-tts==0.1.1 soundfile && pip check && python -c "from qwen_tts import Qwen3TTSModel"
RUN pip install --no-cache-dir --no-deps faster-qwen3-tts==0.3.0 && pip check
WORKDIR /app
COPY requirements-text.txt ./
RUN pip install --no-cache-dir -r requirements-text.txt
COPY audiogen.py neural.py preparation.py prosody.py studio.py studio.html ./
COPY studio_app/ ./studio_app/
COPY static/*.css static/*.js static/vue.LICENSE ./static/
COPY static/components/*.js static/components/*.css ./static/components/
ENTRYPOINT ["python","-u","neural.py"]



