# Bugsy Voice Lab

A self-hosted proof of concept for testing full-duplex voice. AmphionLive runs its official streaming Nemotron encoder and Thinker on CUDA. Pocket TTS speaks on the CPU while the microphone and native yield head remain active. The four Bugsy tools return synthetic data, and the browser shows transcripts, tool events and timing.

## Run on an EC2 T4

Use a Linux x86-64 EC2 instance with one NVIDIA T4. Allow about 60 GiB of free disk for dependencies, Docker build layers and checkpoints. Use 32 GiB of host RAM for the initial test if available. Both are deployment estimates. Install current Docker Engine with Compose V2 and an NVIDIA driver supported on T4. For the CUDA 12.8 wheels, use a supported R570-or-newer driver where available. See the [EC2 driver guide](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/install-nvidia-driver.html), [Docker installation guide](https://docs.docker.com/engine/install/ubuntu/) and [NVIDIA Container Toolkit installation guide](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html).

After installing Docker, the driver and the toolkit package using those guides:

```bash
nvidia-smi
sudo nvidia-ctk runtime configure --runtime=docker
sudo systemctl restart docker
docker run --rm --gpus all nvidia/cuda:12.8.1-base-ubuntu22.04 nvidia-smi
```

Clone your published copy of this repository onto the instance, or transfer the working directory from this Mac:

```bash
cd /Users/tharukachathura/PROJ/bs2
ssh ubuntu@YOUR_EC2_HOST 'mkdir -p ~/bs2'
rsync -av --exclude=.git --exclude=.env --exclude='.venv*' --exclude='__pycache__' \
    --exclude=third_party --exclude=runs --exclude=voices --exclude=tls ./ ubuntu@YOUR_EC2_HOST:~/bs2/
ssh ubuntu@YOUR_EC2_HOST
cd ~/bs2
```

On the instance, from the repository root:

```bash
cp .env.example .env
mkdir -p voices
docker compose build
docker compose run --rm --no-deps voice python -m bugsy.models
docker compose run --rm --no-deps tts python -m bugsy.synth preload
docker compose up -d --wait --wait-timeout 900
docker compose ps
```

The downloads populate separate named volumes. The Thinker snapshot includes merged weights, the tokenizer, projector and duplex heads. The Pocket preload downloads its public English weights and built-in voice state. Startup then loads those weights, warms up the streaming encoder and captures GPU graphs before the web service comes online. Initial downloads and graph warm-up can take several minutes.

### Open port 3001 directly

In the EC2 security group, add an inbound **Custom TCP** rule for port **3001** and choose **My IP** as its source. Apply an equivalent rule if a host firewall is active. Open `http://YOUR_EC2_PUBLIC_IP:3001`. The web container is the only service with a published port. [EC2 security group rules](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/security-group-rules-reference.html)

For an existing installation, set `WEB_BIND=0.0.0.0` in `.env` and run `docker compose up -d --build web`. Downloaded models stay in the existing volumes. The web UI and WebSocket can connect over HTTP. Choose **Enable microphone** to request access. For a private HTTP-only test in Chrome, open `chrome://flags/#unsafely-treat-insecure-origin-as-secure`, add the exact origin `http://YOUR_EC2_PUBLIC_IP:3001`, enable the flag and relaunch Chrome. Restrict the EC2 port to your client IP and use synthetic data because HTTP carries audio unencrypted. [Chromium's testing guidance](https://www.chromium.org/Home/chromium-security/deprecating-powerful-features-on-insecure-origins/)

```bash
docker compose ps
docker compose logs -f voice tts
docker compose restart
docker compose down
```

## Settings and local tests

- The default is 1.7B FP16, one session and an 8,192-slot context. The larger context covers substantially more continuous audio than 2,048 slots. Actual capacity also depends on the prompt, tool inserts and pauses. The 4B checkpoint uses the same integration. Change `THINKER_MODEL`, download that snapshot, then recreate the voice container.
- The pinned CUDA loader supports `none` and experimental `nf4` on a merged checkpoint. FP16 is the T4 default. The server rejects BF16 on pre-Ampere GPUs. Test NF4, 4B, longer contexts and additional sessions on the target GPU individually.
- `USER_CAPTIONS=true` enables the official optional user-caption stream from the Nemotron checkpoint and increases GPU use. The native audio input and yield head run in either case.
- `TTS_MODEL=english` is the official approximately 100M default. Supported smaller official IDs are `english_18m_2026-10`, `english_7m_2026-10` and `english_2m_2026-10`. The built-in `alba` voice is for initial tests. An Australian accent requires a suitable licensed voice. Set `TTS_VOICE_REFERENCE=/voices/example.wav` or `TTS_VOICE_EMBEDDING=/voices/example.safetensors` and place the file in `voices/`. Match the embedding to the selected model. A WAV requires access to the gated cloning weights and a private `HF_TOKEN`.
- To compare against Dots, merge `compose.dots.yaml` and download its checkpoint. That overlay starts voice and web with native Dots and leaves the Pocket service stopped.

```bash
docker compose -f compose.yaml -f compose.dots.yaml build voice web
docker compose -f compose.yaml -f compose.dots.yaml run --rm --no-deps voice python -m bugsy.models
docker compose -f compose.yaml -f compose.dots.yaml up -d --remove-orphans voice web
```

On macOS use the mock suite and the ARM-native CPU container:

```bash
python3 -m venv .venv-test
.venv-test/bin/python -m pip install -r tests/requirements.txt
.venv-test/bin/python -m unittest discover -v
node --test tests/audio.test.cjs
node tests/browser-smoke.mjs  # optional, requires installed Chrome and Node 22
docker compose build tts web
docker compose run --rm --no-deps tts python -m bugsy.synth benchmark --repeat 9
docker compose run --rm --no-deps -v "$PWD/tests:/tests:ro" tts python /tests/real_pocket_smoke.py
```

## Repository

| Path | Purpose |
| --- | --- |
| `bugsy/` | Runtime adapter, Talker pool, Pocket service, binary gateway and synthetic tools |
| `services/` | Voice and TTS images, Nginx proxy, static web UI and audio worklets |
| `scripts/` | Checked upstream patch and Thinker benchmark |
| `tests/` | Mock protocol and audio tests, plus opt-in real Pocket test |
| `docs/` | Project plan, upstream audit, wire protocol and EC2 acceptance tests |

See the [architecture and upstream audit](docs/architecture.md), [wire protocol](docs/protocol.md) and [benchmark and troubleshooting guide](docs/benchmarks.md).
