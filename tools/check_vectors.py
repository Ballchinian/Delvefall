#a library update can shift every new vector and raise no error, so the services' answers are compared with saved ones

import argparse
import json
import os
import sys
import urllib.request

import numpy as np

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
SAVED = os.path.join(ROOT, "tests", "reference_vectors.npz")

#the bar tools/check_embed_parity.py uses
BAR = 1 - 1e-6


def ask_service(url, texts):
    request = urllib.request.Request(url + "/embed", json.dumps({"texts": texts}).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=120) as r:
        answer = json.load(r)
    return answer["vectors"], answer["sha256"]


def ask_daily_update(texts):
    sys.path.insert(0, ROOT)
    from ingest.embed_model import model_release
    from ingest.update import embed
    release = model_release()
    return embed(texts, release), release["sha256"]


def worst_cosine(vectors, saved):
    a = np.asarray(vectors, dtype=np.float64)
    b = np.asarray(saved, dtype=np.float64)
    if a.shape != b.shape:
        raise SystemExit("FAILED. got vectors shaped " + str(a.shape) + ", the saved ones are " + str(b.shape))
    cos = (a * b).sum(axis=1) / (np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1))
    return float(cos.min())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", help="a running model service. default: the daily update's own code")
    ap.add_argument("--save", action="store_true", help="save new vectors, for after a new model is released")
    args = ap.parse_args()

    with np.load(SAVED) as f:
        texts, saved, saved_sha256 = f["texts"].tolist(), f["vectors"], str(f["sha256"])
    vectors, sha256 = ask_service(args.url, texts) if args.url else ask_daily_update(texts)

    if args.save:
        np.savez_compressed(SAVED, texts=texts, vectors=np.asarray(vectors, dtype=np.float32), sha256=sha256)
        print("saved " + str(len(texts)) + " vectors from weights " + sha256[:12])
        return
    if sha256 != saved_sha256:
        raise SystemExit("FAILED. the saved vectors are from weights " + saved_sha256[:12] + " and these are " +
                         sha256[:12] + ". after releasing a new model, run this with --save")
    worst = worst_cosine(vectors, saved)
    print("worst cosine over %d texts: %.9f" % (len(texts), worst))
    #not "worst < BAR", which a nan would pass
    if not worst >= BAR:
        raise SystemExit("FAILED. below the bar of %.6f, so new vectors would not match the stored ones" % BAR)


if __name__ == "__main__":
    main()
