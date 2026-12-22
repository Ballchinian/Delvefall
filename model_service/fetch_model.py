#standard library only, because the Dockerfiles run this before pip

import os
import sys
import json
import time
import shutil
import hashlib
import tarfile
import argparse
import tempfile
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
RELEASE = os.path.join(HERE, "model_release.json")

#in pieces, because the file is 1.25gb
CHUNK = 1 << 20


def release():
    with open(RELEASE, encoding="utf-8") as f:
        return json.load(f)


def stamp_path(dest):
    return os.path.join(dest, ".sha256")


def already_there(dest, sha256):
    #written last, so a stamp means a whole model
    try:
        with open(stamp_path(dest), encoding="utf-8") as f:
            return f.read().strip() == sha256
    except OSError:
        return False


def download(url, path, size, tries=3):
    for attempt in range(tries):
        digest = hashlib.sha256()
        got = 0
        try:
            with urllib.request.urlopen(url, timeout=60) as r, open(path, "wb") as out:
                while True:
                    chunk = r.read(CHUNK)
                    if not chunk:
                        break
                    digest.update(chunk)
                    got += len(chunk)
                    out.write(chunk)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if attempt == tries - 1:
                raise
            print("  download failed (" + str(e) + "), retrying in 5s")
            time.sleep(5)
            continue
        if got == size:
            return digest.hexdigest()
        #a cut connection raises nothing, so the bytes are counted
        if attempt == tries - 1:
            raise SystemExit("the download stopped at " + str(got) + " bytes of " + str(size) +
                             ", " + str(tries) + " times over. the network cut it, and nothing "
                             "here can tell that from a release asset that shrank")
        print("  got " + str(got) + " of " + str(size) + " bytes, retrying in 5s")
        time.sleep(5)


def fetch(dest, force=False):
    rel = release()
    sha256 = rel["sha256"]
    if not force and already_there(dest, sha256):
        print("model already at " + dest + " (" + sha256[:12] + "), nothing to do")
        return dest

    #dest is replaced whole: --dest . would delete the repo
    if os.path.isdir(dest) and os.listdir(dest) and not os.path.exists(stamp_path(dest)):
        raise SystemExit(dest + " holds files and no .sha256, so this script did not put "
                         "them there. point --dest at an empty folder or one it filled before")

    #beside dest, because railway's /tmp is small and a rename needs the same disk
    parent = os.path.dirname(os.path.abspath(dest))
    os.makedirs(parent, exist_ok=True)
    holding = tempfile.mkdtemp(prefix=".fetch-", dir=parent)
    tar_path = os.path.join(holding, "model.tar")
    unpacked = os.path.join(holding, "model")
    try:
        print("downloading " + rel["file"] + " from " + rel["tag"] + "...")
        got = download(rel["url"], tar_path, rel["bytes"])
        if got != sha256:
            raise SystemExit("sha256 mismatch: model_release.json says " + sha256 +
                             ", the download is " + got + ". the right number of bytes and "
                             "the wrong ones, so the release asset was replaced")
        print("  sha256 ok, extracting...")
        with tarfile.open(tar_path, "r:") as tar:
            #refuses paths and links that leave the folder
            tar.extractall(unpacked, filter="data")
        #stamped, then renamed, so dest is always a whole model
        with open(stamp_path(unpacked), "w", encoding="utf-8") as f:
            f.write(sha256 + "\n")
        if os.path.exists(dest):
            os.rename(dest, os.path.join(holding, "old"))
        os.rename(unpacked, dest)
    finally:
        shutil.rmtree(holding, ignore_errors=True)

    print("model ready at " + dest)
    return dest


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dest", required=True, help="folder to unpack the weights into")
    ap.add_argument("--force", action="store_true", help="fetch again even if the hash matches")
    args = ap.parse_args()
    fetch(args.dest, force=args.force)


if __name__ == "__main__":
    sys.exit(main())
