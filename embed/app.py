#no outbound connections: one would keep the service from sleeping

import os
import time

#before sentence_transformers loads, or it calls hugging face
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

import torch
from flask import Flask, jsonify, request
from sentence_transformers import SentenceTransformer

#torch counts the host's cores: with no cap, 20 line requests never finished on 2026-09-22
THREADS = int(os.environ.get("EMBED_THREADS", "8"))
print("torch would run %d threads, the host shows %s cpus, running %d"
      % (torch.get_num_threads(), os.cpu_count(), THREADS), flush=True)
torch.set_num_threads(THREADS)

#the prefix the model was trained with. must match ingest/embed_model.py, compared by tools/check_sync.py
EMBED_PROMPT = "task: sentence similarity | query: "

#the longest stored card is 19 lines, and the longest line 510 characters
MAX_TEXTS = 20
MAX_CHARS = 600

MODEL_DIR = os.environ.get("EMBED_MODEL_DIR", "/model")


def model_sha256():
    try:
        with open(os.path.join(MODEL_DIR, ".sha256"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


SHA256 = model_sha256()

#at import, so the three seconds are not in a visitor's request
model = SentenceTransformer(MODEL_DIR, device="cpu")

app = Flask(__name__)


@app.get("/health")
def health():
    #the model is left alone, because waking is the slow part
    return jsonify({"ok": True, "sha256": SHA256})


@app.post("/embed")
def embed():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "send a json object"}), 400
    texts = body.get("texts")
    if not isinstance(texts, list) or not texts:
        return jsonify({"error": "texts must be a non-empty list"}), 400
    if len(texts) > MAX_TEXTS:
        return jsonify({"error": "at most %d texts, got %d" % (MAX_TEXTS, len(texts))}), 400
    for t in texts:
        if not isinstance(t, str):
            return jsonify({"error": "every text must be a string"}), 400
        if len(t) > MAX_CHARS:
            return jsonify({"error": "at most %d characters a text" % MAX_CHARS}), 400

    #the same arguments as ingest/update.py, because batch_size changes the answer
    started = time.monotonic()
    vectors = model.encode(texts, batch_size=64, show_progress_bar=False,
                           normalize_embeddings=True, prompt=EMBED_PROMPT)
    #never what was typed
    print("embedded %d lines in %.2fs" % (len(texts), time.monotonic() - started), flush=True)
    #repr() of a float32 reads back exactly
    return jsonify({"vectors": [[float(x) for x in row] for row in vectors],
                    "sha256": SHA256})
