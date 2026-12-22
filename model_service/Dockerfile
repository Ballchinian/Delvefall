#built with model_service/ as the root, so nothing else in the repo is here
FROM python:3.12-slim

WORKDIR /app

#in the image, so a wake downloads nothing. before pip, because a layer rebuilds all after it
COPY model_release.json fetch_model.py ./
RUN python fetch_model.py --dest /model

#the cpu wheel first, or pip pulls a 2gb cuda build. the same version as ingest/requirements.txt
RUN pip install --no-cache-dir torch==2.12.1 --index-url https://download.pytorch.org/whl/cpu

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .

ENV EMBED_MODEL_DIR=/model \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    PYTHONUNBUFFERED=1

#one worker, because each holds 1.25gb. one thread, because torch uses every core. [::] because railway is ipv6
CMD gunicorn --bind [::]:$PORT --workers 1 --threads 1 --timeout 120 app:app
