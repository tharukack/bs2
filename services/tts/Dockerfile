FROM python:3.12.13-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONPATH=/app HF_HOME=/cache/huggingface CUDA_VISIBLE_DEVICES=""
RUN apt-get update && apt-get install -y --no-install-recommends git libsndfile1 libgomp1 \
    && rm -rf /var/lib/apt/lists/*
ARG POCKET_REV=e6d97d446bb145d0f188088e8f589753354ffe09
COPY services/tts/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch==2.10.0 \
    && pip install --no-cache-dir -r /tmp/requirements.txt \
    && pip install --no-cache-dir --no-build-isolation --no-deps "pocket-tts @ git+https://github.com/kyutai-labs/pocket-tts.git@$POCKET_REV"
COPY bugsy /app/bugsy
WORKDIR /app
CMD ["python", "-m", "bugsy.synth"]
