#the daily card update as a railway scheduled job. it needs common/ and embed/ as
#well as ingest/, so railway builds it from the repo root with
#RAILWAY_DOCKERFILE_PATH=ingest/Dockerfile
FROM python:3.12-slim

WORKDIR /app

#the weights go into the image, so a run never downloads the 1.25gb. before the
#pip layers because a layer rebuilds everything after it
COPY embed/model_release.json embed/fetch_model.py embed/
RUN python embed/fetch_model.py --dest /model

#the cpu wheel first and from pytorch's own index, or pip pulls a 2gb+ cuda build
RUN pip install --no-cache-dir torch==2.12.1 --index-url https://download.pytorch.org/whl/cpu

COPY ingest/requirements.txt ingest/
RUN pip install --no-cache-dir -r ingest/requirements.txt

COPY common/ common/
COPY ingest/ ingest/

#railway's containers report the host's 48 cpus and torch and numpy start a
#thread for each, which left the embed service slower than 8 did
ENV EMBED_MODEL_DIR=/model \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    OMP_NUM_THREADS=4 \
    PYTHONUNBUFFERED=1

CMD ["python", "-m", "ingest.daily"]