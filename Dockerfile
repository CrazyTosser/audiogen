FROM python:3.11-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/usr/local UV_NO_CACHE=1
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends sox libsndfile1 libgomp1 && rm -rf /var/lib/apt/lists/*
RUN uv pip install --system torch==2.8.0 torchaudio==2.8.0 --index-url https://download.pytorch.org/whl/cu128
RUN uv pip install --system qwen-tts==0.1.1 soundfile && python -c "from qwen_tts import Qwen3TTSModel"
RUN uv pip install --system --no-deps faster-qwen3-tts==0.3.0
WORKDIR /app
COPY pyproject.toml uv.lock ./
# Preserve the CUDA and TTS packages installed in the preceding layers.
RUN uv sync --locked --no-dev --no-install-project --inexact && uv pip check --system
COPY audiogen.py neural.py preparation.py prosody.py studio.py studio.html ./
COPY studio_app/ ./studio_app/
COPY static/*.css static/*.js static/vue.LICENSE ./static/
COPY static/components/*.js static/components/*.css ./static/components/
ENTRYPOINT ["python","-u","neural.py"]



