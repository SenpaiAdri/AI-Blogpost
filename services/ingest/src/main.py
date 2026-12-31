"""Thin CLI entrypoint — all pipeline logic lives in :mod:`pipeline`."""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pipeline.orchestrator import main


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="AI Blog Post ingestion pipeline")
    parser.add_argument(
        "--stage",
        choices=("all", "discover", "process"),
        default=None,
        help="Pipeline stage to execute (defaults to INGEST_STAGE or 'all').",
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = parse_args()
    main(stage=args.stage)
