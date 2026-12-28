FROM reader AS standard
RUN pip install --no-cache-dir psutil==6.1.1
RUN pip install --no-cache-dir --no-deps faster-qwen3-tts==0.3.0 && pip check && python -c "from faster_qwen3_tts import FasterQwen3TTS"
COPY benchmark.py ./
ENTRYPOINT ["python", "-u", "benchmark.py"]

FROM standard AS extended
RUN pip install --no-cache-dir einops "https://github.com/Dao-AILab/flash-attention/releases/download/v2.8.3/flash_attn-2.8.3+cu12torch2.8cxx11abiTRUE-cp311-cp311-linux_x86_64.whl#sha256=3d41b2fc55753faa7f45d6568ea73a96b96afb48b82994ab9b49bcbcb6c87588" && python -c "import torch, flash_attn"
