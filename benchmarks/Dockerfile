FROM reader
RUN pip install --no-cache-dir --no-deps faster-qwen3-tts==0.3.0 && pip check && python -c "from faster_qwen3_tts import FasterQwen3TTS"
COPY benchmark.py ./
ENTRYPOINT ["python", "-u", "benchmark.py"]
