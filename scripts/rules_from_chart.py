#!/usr/bin/env python3
"""Turn PrometheusRule objects in `helm template` output into a plain rule file.

promtool reads rule files, not Kubernetes objects.
Tests then run on the exact rules the chart renders.

Usage:

    helm template job-api helm/job-api -n jobs | scripts/rules_from_chart.py - -o build/rules.yaml
"""

import argparse
import sys

import yaml


def convert(text: str) -> dict:
    """Return {"groups": [...]} from all PrometheusRule objects in the text."""
    groups = []
    for doc in yaml.safe_load_all(text):
        if doc and doc.get("kind") == "PrometheusRule":
            groups.extend(doc["spec"].get("groups", []))
    if not groups:
        raise ValueError("no PrometheusRule with rule groups found in the input")
    return {"groups": groups}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("input", help="file with rendered manifests, or - for standard input")
    parser.add_argument("-o", "--output", help="output file (default: standard output)")
    args = parser.parse_args(argv)

    if args.input == "-":
        text = sys.stdin.read()
    else:
        with open(args.input) as handle:
            text = handle.read()
    try:
        rules = convert(text)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    out = yaml.safe_dump(rules, sort_keys=False, width=200)
    if args.output:
        with open(args.output, "w") as handle:
            handle.write(out)
    else:
        sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
