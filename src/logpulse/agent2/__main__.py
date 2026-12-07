"""python -m logpulse.agent2 --dataset openstack"""

import argparse
import json
import logging
import re
import sys

from . import pipeline


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="logpulse.agent2", description="Anomaly detection")
    parser.add_argument("--dataset", required=True, help="dataset id already processed by Agent 1")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", args.dataset):
        print("dataset id must be lowercase letters, digits and underscores", file=sys.stderr)
        return 2
    try:
        print(json.dumps(pipeline.run(args.dataset), indent=2))
    except pipeline.Agent2Error as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
