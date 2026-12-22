#--source is the hugging face snapshot. training/models/ holds an older model

import os
import sys
import json
import time
import hashlib
import tarfile
import argparse

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
NOTICE = os.path.join(ROOT, "model_service", "NOTICE")
RELEASE = os.path.join(ROOT, "model_service", "model_release.json")

REPO = "Ballchinian/Delvefall"
NAME = "mtg-tagtuned-embeddinggemma-300m"

#without modules.json it loads with the wrong pooling and no error
REQUIRED = ("config.json", "config_sentence_transformers.json", "modules.json",
            "model.safetensors", "tokenizer.json", "tokenizer_config.json")

CHUNK = 1 << 20


def files_in(source):
    out = []
    for dirpath, dirnames, filenames in os.walk(source):
        dirnames.sort()
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, source).replace(os.sep, "/")
            #the cache keeps lock files beside the weights
            if rel.startswith(".") or rel.endswith(".lock"):
                continue
            out.append((rel, full))
    return sorted(out)


def build(source, out_dir, revision):
    missing = [f for f in REQUIRED if not os.path.exists(os.path.join(source, f))]
    if missing:
        raise SystemExit(source + " is missing " + ", ".join(missing) +
                         ". is this a sentence-transformers folder?")

    members = files_in(source)
    tar_name = NAME + "-" + revision[:7] + ".tar"
    tar_path = os.path.join(out_dir, tar_name)
    os.makedirs(out_dir, exist_ok=True)

    print("packing " + str(len(members) + 1) + " files into " + tar_path)
    with tarfile.open(tar_path, "w", format=tarfile.PAX_FORMAT) as tar:
        for rel, full in members + [("NOTICE", NOTICE)]:
            info = tarfile.TarInfo(rel)
            info.size = os.path.getsize(full)
            #so the hash depends only on the bytes
            info.mtime = 0
            info.mode = 0o644
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            with open(full, "rb") as f:
                tar.addfile(info, f)
            print("  %-42s %9.1f mb" % (rel, info.size / 1e6))

    digest = hashlib.sha256()
    with open(tar_path, "rb") as f:
        while True:
            chunk = f.read(CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    sha256 = digest.hexdigest()

    tag = "model-" + revision[:7]
    record = {
        "tag": tag,
        "file": tar_name,
        "url": "https://github.com/" + REPO + "/releases/download/" + tag + "/" + tar_name,
        "sha256": sha256,
        "hf_revision": revision,
        "hf_repo": "BallchinianMan/" + NAME,
        "bytes": os.path.getsize(tar_path),
        "built": time.strftime("%Y-%m-%d"),
    }
    with open(RELEASE, "w", encoding="utf-8", newline="\n") as f:
        json.dump(record, f, indent=2)
        f.write("\n")

    print("\n%.2f gb, sha256 %s" % (record["bytes"] / 1e9, sha256))
    print("wrote model_service/model_release.json")
    print("\nnext, by hand:")
    print("  1. gh release create " + tag + " " + tar_path + " --repo " + REPO)
    print("     (or the releases page: new release, tag " + tag + ", attach the tar)")
    print("  2. python model_service/fetch_model.py --dest <a scratch folder>   to prove the url and hash")
    print("  3. commit model_service/model_release.json")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True, help="the sentence-transformers folder to pack")
    #no default: 1.25gb inside the repo is one git add away from a refused push
    ap.add_argument("--out", required=True, help="a folder OUTSIDE the repo to write the tar into")
    ap.add_argument("--revision", help="the hugging face revision. default: the source folder's name")
    args = ap.parse_args()
    revision = args.revision or os.path.basename(os.path.normpath(args.source))
    if len(revision) < 7:
        raise SystemExit("--revision looks wrong (" + revision + "): it names the tag and the file")
    build(args.source, args.out, revision)


if __name__ == "__main__":
    sys.exit(main())
