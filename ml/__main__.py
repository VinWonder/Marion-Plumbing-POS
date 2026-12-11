"""Command line entry point.

    python -m ml init-db                 # (re)create the `marion` schema from database/schema.sql
    python -m ml seed [--orders 9000]    # load the synthetic bootstrap dataset
    python -m ml features                # build + persist feature datasets
    python -m ml train                   # build features and train/register all models
    python -m ml all                     # init-db + seed + train
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any, Callable

from . import db, features, pipelines, synthetic
from .config import settings


def _print_table(title: str, rows: dict[str, Any]) -> None:
    print(f"\n{title}")
    width = max((len(k) for k in rows), default=0)
    for key, value in rows.items():
        print(f"  {key.ljust(width)}  {value}")


def cmd_init_db(_: argparse.Namespace) -> None:
    db.apply_schema()
    print(f"Schema applied from {settings.schema_file}")


def cmd_seed(args: argparse.Namespace) -> None:
    with db.connect() as conn:
        existing = conn.execute("SELECT count(*) FROM orders").fetchone()[0]
    if existing:
        sys.exit(f"Refusing to seed: {existing} orders already exist. Run `python -m ml init-db` first.")
    started = time.perf_counter()
    with db.pipeline_run("seed_synthetic") as run:
        counts = synthetic.generate(n_orders=args.orders, n_customers=args.customers, n_leads=args.leads,
                                    days=args.days, seed=args.seed)
        run["rows_processed"] = sum(counts.values())
        run["details"] = counts
    _print_table(f"Seeded synthetic data in {time.perf_counter() - started:.1f}s", counts)


def cmd_features(_: argparse.Namespace) -> dict[str, tuple]:
    with db.pipeline_run("feature_engineering") as run:
        datasets = features.build_all(save=True)
        shapes = {name: f"{frame.shape[0]} rows x {frame.shape[1]} cols" for name, (frame, _) in datasets.items()}
        run["rows_processed"] = sum(frame.shape[0] for frame, _ in datasets.values())
        run["details"] = shapes
    _print_table(f"Feature datasets written to {settings.feature_dir}", shapes)
    return datasets


def cmd_train(args: argparse.Namespace) -> None:
    datasets = cmd_features(args)
    baskets, sku_map = features.build_baskets()
    jobs: list[tuple[str, Callable[[], pipelines.TrainResult]]] = [
        ("delivery_cost", lambda: pipelines.train_delivery_cost(*datasets["delivery_cost"])),
        ("dynamic_pricing", lambda: pipelines.train_dynamic_pricing(*datasets["dynamic_pricing"])),
        ("fraud", lambda: pipelines.train_fraud(*datasets["fraud"])),
        ("lead_scoring", lambda: pipelines.train_lead_scoring(*datasets["lead_scoring"])),
        ("fundi_bundler", lambda: pipelines.mine_bundles(baskets, sku_map)),
        ("product_segments", lambda: pipelines.cluster_products(*datasets["product_segments"])),
    ]
    failures = 0
    for name, job in jobs:
        started = time.perf_counter()
        try:
            with db.pipeline_run(f"train_{name}") as run:
                result = job()
                run["rows_processed"] = result.rows
                run["details"] = {"model_id": result.model_id, "metrics": result.metrics}
        except Exception as exc:  # keep training the remaining models; the failure is logged in ml_pipeline_runs
            failures += 1
            print(f"\n[FAILED] {name}: {exc}")
            continue
        headline = {k: v for k, v in result.metrics.items()
                    if not isinstance(v, (dict, list)) and k not in ("train_rows", "test_rows")}
        headline = {k: round(v, 4) if isinstance(v, float) else v for k, v in headline.items()}
        _print_table(f"[OK] {name} -> ml_models.id={result.model_id} ({result.algorithm}, "
                     f"{result.rows} rows, {time.perf_counter() - started:.1f}s)", headline)
        if name == "fundi_bundler":
            for rule in result.metrics["top_rules"][:5]:
                print(f"    {json.dumps(rule)}")
        if name == "product_segments":
            for label, skus in result.metrics["segments"].items():
                print(f"    {label}: {', '.join(skus)}")
            print(f"    Top Trending (badge): {', '.join(result.metrics['trending_now'])}")
    if failures:
        sys.exit(f"{failures} training job(s) failed; see ml_pipeline_runs for details.")


def cmd_all(args: argparse.Namespace) -> None:
    cmd_init_db(args)
    cmd_seed(args)
    cmd_train(args)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ml", description="Marion Plumbing data science pipeline")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, func, help_text in (
        ("init-db", cmd_init_db, "drop and recreate the marion schema"),
        ("seed", cmd_seed, "load the synthetic bootstrap dataset"),
        ("features", cmd_features, "build and persist feature datasets"),
        ("train", cmd_train, "build features, train and register all models"),
        ("all", cmd_all, "init-db + seed + train"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.set_defaults(func=func)
        if name in ("seed", "all"):
            p.add_argument("--orders", type=int, default=9000)
            p.add_argument("--customers", type=int, default=1600)
            p.add_argument("--leads", type=int, default=1500)
            p.add_argument("--days", type=int, default=540)
            p.add_argument("--seed", type=int, default=settings.random_seed)
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
