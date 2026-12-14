FROM python:3.12.13-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONPATH=/app:/opt/amphion/model_serving \
    AMPHIONLIVE_DOTS_SRC=/opt/dots/src HF_HOME=/cache/huggingface
RUN apt-get update && apt-get install -y --no-install-recommends git ffmpeg libsndfile1 libgomp1 build-essential \
    && rm -rf /var/lib/apt/lists/*
ARG AMPHION_REV=8e3ecb2b01454370f0c544c22f98da75835af54b
ARG NEMO_REV=097dfe9e2f55baf653b83035868bdc89849f1b47
ARG DOTS_REV=b65ca7149fb43b8fb8d52916aa12738deda7b188
RUN git init /opt/amphion && git -C /opt/amphion fetch --depth 1 https://github.com/AmphionTeam/AmphionLive.git "$AMPHION_REV" \
    && git -C /opt/amphion checkout --detach FETCH_HEAD \
    && git init /opt/dots && git -C /opt/dots fetch --depth 1 https://github.com/rednote-hilab/dots.tts.git "$DOTS_REV" \
    && git -C /opt/dots checkout --detach FETCH_HEAD
WORKDIR /opt/amphion/model_serving
COPY services/voice/requirements.txt /tmp/bugsy.txt
RUN pip install --no-cache-dir torch==2.10.0 torchaudio==2.10.0 --index-url https://download.pytorch.org/whl/cu128 \
    && pip install --no-cache-dir -r requirements.txt -r requirements-nemo.txt -r /tmp/bugsy.txt -c constraints.txt \
    && pip install --no-cache-dir --no-deps "nemo_toolkit @ git+https://github.com/NVIDIA-NeMo/Speech.git@$NEMO_REV"
# NeMo's encoder import transitively loads the HF dataset and diarization adapters.
# Keep this after the CUDA layer so an existing deployment can reuse that layer.
RUN pip install --no-cache-dir -c constraints.txt -c requirements.txt -c requirements-nemo.txt \
        datasets==4.4.1 pyarrow==22.0.0 ipython==9.10.0 \
    && python -c "from nemo.collections.asr.modules import AudioToMelSpectrogramPreprocessor, ConformerEncoder"
COPY scripts/patch_amphion.py /tmp/patch_amphion.py
RUN python /tmp/patch_amphion.py /opt/amphion/model_serving
COPY bugsy /app/bugsy
CMD ["python", "-m", "bugsy.gateway"]
