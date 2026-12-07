"""python -m logpulse.cli {inspect,run,approve} --input PATH --dataset ID"""

import argparse
import json
import logging
import sys

from .agent1 import pipeline
from .agent1.adaptation import AdaptationError, get_provider


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="logpulse", description="LogPulse Agent 1")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (("inspect", "profile a dataset"), ("run", "run the full pipeline"),
                            ("approve", "approve a reviewed configuration")):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--input", required=True, help="log file or folder")
        command.add_argument("--dataset", required=True, help="dataset id, e.g. openstack")
        command.add_argument("--mask", help="regex; its first group is hidden from reports "
                                            "and the AI provider, e.g. for labels")
        if name != "inspect":
            command.add_argument("--config", required=name == "approve", help="parser config file")
        if name == "run":
            command.add_argument("--provider", help="none | anthropic | mock")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    try:
        if args.command == "inspect":
            profile, _, _ = pipeline.inspect(args.input, args.dataset, mask=args.mask)
            result = {k: profile[k] for k in
                      ("total_records", "skipped_files", "candidate_match_rates")}
        elif args.command == "approve":
            checked = pipeline.approve(args.input, args.dataset, args.config, mask=args.mask)
            result = {"status": checked["status"], "warnings": checked["warnings"],
                      "approved": True}
        else:
            result = pipeline.run(args.input, args.dataset, config_path=args.config,
                                  provider=get_provider(args.provider), mask=args.mask)
            result.pop("input_sha256")
    except (pipeline.PipelineError, AdaptationError, FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
