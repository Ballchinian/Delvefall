#the exam triplets are only measured, never trained on

import os
import sys
import json
import random
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

random.seed(7)
HERE = os.path.dirname(os.path.abspath(__file__))

#seven tags hold 23% of the pairs
TAG_CAP = 300


def load_tag_pairs():
    rows = load_jsonl("train_tag_pairs.jsonl")
    by_tag = {}
    for r in rows:
        by_tag.setdefault(r["positive"], []).append(r)
    out = []
    for tag, group in sorted(by_tag.items()):
        random.shuffle(group)
        out.extend(group[:TAG_CAP])
    random.shuffle(out)
    capped = sum(1 for g in by_tag.values() if len(g) > TAG_CAP)
    print("  %d pairs over %d tags, %d tags capped at %d"
          % (len(out), len(by_tag), capped, TAG_CAP))
    return out


def load_jsonl(name):
    path = os.path.join(HERE, "traindata", name)
    if not os.path.exists(path):
        print("missing " + name + ", skipping it")
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(l) for l in f]


def main():
    ap = argparse.ArgumentParser()
    #already 768 dims, so nothing downstream changes
    ap.add_argument("--model", default="BallchinianMan/mtg-tuned-embeddinggemma-300m")
    ap.add_argument("--epochs", type=int, default=1)
    ap.add_argument("--batch", type=int, default=0, help="0 picks one based on model size")
    ap.add_argument("--limit", type=int, default=0,
                    help="train on this many rows per dataset, for smoke testing the wiring")
    args = ap.parse_args()

    import torch
    from datasets import Dataset
    from sentence_transformers import SentenceTransformer, SentenceTransformerTrainer, SentenceTransformerTrainingArguments
    #v5 moved these, and colab installs the latest
    try:
        from sentence_transformers.sentence_transformer.losses import MultipleNegativesRankingLoss
        from sentence_transformers.sentence_transformer.evaluation import (
            TripletEvaluator, InformationRetrievalEvaluator)
        from sentence_transformers.sentence_transformer.training_args import BatchSamplers
    except ImportError:
        from sentence_transformers.losses import MultipleNegativesRankingLoss
        from sentence_transformers.evaluation import TripletEvaluator, InformationRetrievalEvaluator
        from sentence_transformers.training_args import BatchSamplers
    from bakeoff_lines import TRIPLETS
    from common.cards import clean_line

    is_gemma = "gemma" in args.model.lower()
    #embeddinggemma expects a prompt, and the tuned model has to keep using the same one
    prefix = "task: sentence similarity | query: " if is_gemma else ""
    batch = args.batch or (16 if is_gemma else 64)

    print("loading data...")
    train_sets = {}

    print("line -> tag pairs:")
    tag_pairs = load_tag_pairs()
    if not tag_pairs:
        print("no train_tag_pairs.jsonl. build it with:")
        print("  python training/make_training.py")
        sys.exit(1)
    train_sets["tags"] = Dataset.from_dict({
        "anchor": [prefix + r["anchor"] for r in tag_pairs],
        "positive": [prefix + r["positive"] for r in tag_pairs],
    })

    #near misses, which a random row in the batch rarely is
    tag_trips = load_jsonl("train_tag_triplets.jsonl")
    if tag_trips:
        print("  plus " + str(len(tag_trips)) + " sibling triplets")
        train_sets["tag_triplets"] = Dataset.from_dict({
            "anchor": [prefix + r["anchor"] for r in tag_trips],
            "positive": [prefix + r["positive"] for r in tag_trips],
            "negative": [prefix + r["negative"] for r in tag_trips],
        })

    #a guard against forgetting, not a target
    ev_a, ev_p, ev_n = [], [], []
    for num, name, anchor, pos, neg in TRIPLETS:
        ev_a.append(prefix + clean_line(anchor[1], anchor[0]))
        ev_p.append(prefix + clean_line(pos[1][0], pos[0]))
        ev_n.append(prefix + clean_line(neg[1][0], neg[0]))
    evaluator = TripletEvaluator(anchors=ev_a, positives=ev_p, negatives=ev_n, name="exam")

    #the number that decides a retrain
    tag_ir = None
    held = load_jsonl("tag_testset.jsonl")
    tag_text = {r["positive"].split(":")[0]: r["positive"] for r in load_jsonl("train_tag_pairs.jsonl")}
    corpus = {slug: prefix + text for slug, text in tag_text.items()}
    queries, relevant = {}, {}
    for i, h in enumerate(held):
        gold = {t for t in h["tags"] if t in corpus}
        if not gold:
            continue
        queries["q" + str(i)] = prefix + h["line"]
        relevant["q" + str(i)] = gold
    if queries:
        tag_ir = InformationRetrievalEvaluator(
            queries=queries, corpus=corpus, relevant_docs=relevant,
            accuracy_at_k=[1, 10], precision_recall_at_k=[1, 10], map_at_k=[10],
            name="tags", show_progress_bar=False)
        print("tag retrieval evaluator: " + str(len(queries)) + " held out lines against "
              + str(len(corpus)) + " tags")

    if args.limit:
        train_sets = {k: v.select(range(min(args.limit, len(v)))) for k, v in train_sets.items()}
        print("LIMIT: " + str(args.limit) + " rows per dataset, this is a smoke test not a run")

    print("loading " + args.model + "...")
    model = SentenceTransformer(args.model, model_kwargs={"torch_dtype": torch.float32})
    print("exam before training:", evaluator(model))
    if tag_ir:
        print("tags before training:", tag_ir(model))

    #the base may already be tuned, and the name would stack
    stem = args.model.split("/")[-1]
    for old in ("mtg-tuned-", "mtg-tagtuned-"):
        if stem.startswith(old):
            stem = stem[len(old):]
    out_dir = os.path.join(HERE, "models", "mtg-tagtuned-" + stem)
    os.makedirs(os.path.dirname(out_dir), exist_ok=True)
    loss = MultipleNegativesRankingLoss(model)
    losses = {name: loss for name in train_sets}

    train_args = SentenceTransformerTrainingArguments(
        output_dir=out_dir + "-checkpoints",
        num_train_epochs=args.epochs,
        per_device_train_batch_size=batch,
        learning_rate=2e-5,
        #a ratio in v5 and a step count in v4
        warmup_steps=0.1,
        fp16=torch.cuda.is_available() and not is_gemma,  #a T4 has no bf16
        eval_strategy="no",
        save_strategy="no",
        logging_steps=100,
        report_to=[],
        #two rows sharing a line or a tag would push a line away from its own tags
        batch_sampler=BatchSamplers.NO_DUPLICATES,
    )
    trainer = SentenceTransformerTrainer(
        model=model,
        args=train_args,
        train_dataset=train_sets,
        loss=losses,
    )
    trainer.train()

    print("exam after training:", evaluator(model))
    if tag_ir:
        print("tags after training:", tag_ir(model))
    model.save_pretrained(out_dir)
    print("\nsaved to " + out_dir)
    print("next: upload it to a new hugging face repo, then judge it in the trial column with")
    print("  python -m ingest.backfill_embeddings --model <the new repo> --index")
    print("changing EMBED_MODEL first would overwrite the live vectors")


if __name__ == "__main__":
    main()
