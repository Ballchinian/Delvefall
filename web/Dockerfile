#built from the repo root, because the site needs common/ too
FROM python:3.13-slim

WORKDIR /app

COPY web/requirements.txt web/
RUN pip install --no-cache-dir -r web/requirements.txt

COPY common/ common/
COPY web/ web/

ENV PYTHONUNBUFFERED=1

WORKDIR /app/web
CMD gunicorn --bind 0.0.0.0:$PORT --workers 2 --threads 4 app:app
