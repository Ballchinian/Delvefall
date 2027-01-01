#built from the repo root, because it needs common/ too
FROM python:3.12-slim

WORKDIR /app

#in the image, so a run never downloads 1.25gb. before pip, because a layer rebuilds all after it
COPY ingest/model_release.json ingest/fetch_model.py ingest/
RUN python ingest/fetch_model.py --dest /model

COPY ingest/requirements.txt ingest/
#the cpu wheel first, or pip pulls a 2gb cuda build
RUN pip install --no-cache-dir "$(grep '^torch==' ingest/requirements.txt)" --index-url https://download.pytorch.org/whl/cpu
RUN pip install --no-cache-dir -r ingest/requirements.txt

COPY common/ common/
COPY ingest/ ingest/

#torch and numpy see the host's 48 cores and start a thread for each
ENV EMBED_MODEL_DIR=/model \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    OMP_NUM_THREADS=4 \
    PYTHONUNBUFFERED=1

CMD ["python", "-m", "ingest.daily"]