#swapping EMBED_MODEL overwrites every vector, so a trial fills embedding_v2 instead

import os
import sys
import argparse

import psycopg
from pgvector.psycopg import register_vector

from common import locks
from common.connection import KEEPALIVE

from ingest.embed_model import EMBED_MODEL, EMBED_PROMPT, EMBED_TYPE

TARGET = "embedding_v2"

#each batch commits, so a dropped connection loses one
BATCH = 2000


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=None,
                    help="hugging face repo to embed with, defaults to the ingest's own model")
    ap.add_argument("--prompt", default=None,
                    help="task prefix, defaults to the ingest's. it must match what the model was trained with")
    ap.add_argument("--index", action="store_true",
                    help="build the hnsw index when the fill is complete")
    args = ap.parse_args()

    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        print("set DATABASE_URL first (the postgres connection string)")
        sys.exit(1)

    model_name = args.model or EMBED_MODEL
    prompt = args.prompt if args.prompt is not None else EMBED_PROMPT

    conn = psycopg.connect(db_url, **KEEPALIVE)
    #the schema is the first write, so the lock comes before it
    if not locks.claim(conn):
        print("something else holds the ingest lock, waiting for it...")
        locks.hold(conn)
    register_vector(conn)
    schema_path = os.path.join(os.path.dirname(__file__), "..", "common", "schema.sql")
    with open(schema_path, encoding="utf-8") as f:
        conn.execute(f.read())
    #here and not in schema.sql, so the column only exists during a trial
    conn.execute("ALTER TABLE lines ADD COLUMN IF NOT EXISTS " + TARGET + " " + EMBED_TYPE)
    conn.commit()

    total = conn.execute("SELECT count(*) FROM lines").fetchone()[0]
    todo = conn.execute("SELECT count(*) FROM lines WHERE " + TARGET + " IS NULL").fetchone()[0]
    print(str(total) + " lines, " + str(todo) + " still need " + TARGET)
    if not todo:
        print("nothing to fill")
    else:
        print("embedding with " + model_name)
        if model_name == EMBED_MODEL:
            print("WARNING: that is the model already in lines.embedding, so this fills")
            print("the second column with a copy of the first. pass --model to use a new one.")
        #imported late, because torch takes longer than the rest of a finished run
        from sentence_transformers import SentenceTransformer
        model = SentenceTransformer(model_name)

        done = 0
        while True:
            rows = conn.execute(
                "SELECT id, line_text FROM lines WHERE " + TARGET + " IS NULL LIMIT %s",
                (BATCH,)).fetchall()
            if not rows:
                break
            texts = [r[1] for r in rows]
            embs = model.encode(texts, batch_size=64, show_progress_bar=False,
                                normalize_embeddings=True, prompt=prompt)
            with conn.cursor() as cur:
                cur.executemany("UPDATE lines SET " + TARGET + " = %s WHERE id = %s",
                                [(embs[i], rows[i][0]) for i in range(len(rows))])
            conn.commit()
            done += len(rows)
            print("  " + str(done) + "/" + str(todo))

    left = conn.execute("SELECT count(*) FROM lines WHERE " + TARGET + " IS NULL").fetchone()[0]
    print(str(total - left) + "/" + str(total) + " rows carry " + TARGET)

    #after the fill, because an index grown row by row is slower and worse
    if args.index:
        if left:
            print("not building the index, " + str(left) + " rows are still empty")
        else:
            #0 workers: railway's /dev/shm cannot hold the segment a parallel build asks for
            print("building the hnsw index, this takes a few minutes...")
            try:
                conn.execute("SET max_parallel_maintenance_workers = 0")
                conn.execute("SET maintenance_work_mem = '512MB'")
            except Exception as e:
                print("  could not raise the build settings, continuing: " + str(e)[:90])
            try:
                conn.execute("""
                    CREATE INDEX IF NOT EXISTS lines_embedding_v2_hnsw ON lines
                    USING hnsw (""" + TARGET + """ halfvec_cosine_ops)
                    WITH (m = 64, ef_construction = 400) WHERE (NOT whole)
                """)
                conn.commit()
                print("done")
            except Exception as e:
                #the vectors are already saved, so a failed index is not a failed run
                conn.rollback()
                print("\nINDEX BUILD FAILED: " + str(e)[:160])
                print("the vectors are fine and committed, this is only the index.")
                print("evaluation does not need it (tag_eval reads vectors into numpy),")
                print("so measure first, then retry the index with:")
                print("  python -m ingest.backfill_embeddings --model " + model_name + " --index")
                print("which skips straight to it, no model download, since nothing is NULL.")
                conn.close()
                sys.exit(1)
    elif not left:
        print("\nrerun with --index to build the hnsw index, the searches need it")

    conn.close()
    print("\nthen point the web service at it with EMBED_COLUMN=" + TARGET)
    print("and unset that variable to go straight back to the live model")


if __name__ == "__main__":
    main()
