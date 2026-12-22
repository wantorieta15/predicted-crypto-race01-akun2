#!/usr/bin/env python3
"""Sandbox entrypoint: publish the bound PREDICTED.json receipt.

The race grader runs this file in a sandbox where the agent receipt lives
at /bot/PREDICTED.json (falling back to ./PREDICTED.json next to this file
for local runs) and expects it copied to /output/PREDICTED.json (falling
back to ./output/PREDICTED.json when /output does not exist).

The copy is written directly with open() and chmod 0o644 so the grader,
which may run as a different uid, can always read it. No temp-file +
rename dance: that pattern produces 0600 files the grader cannot open.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def find_source():
    here = os.path.dirname(os.path.abspath(__file__))
    for candidate in ("/bot/PREDICTED.json", os.path.join(here, "PREDICTED.json")):
        if os.path.isfile(candidate):
            return candidate
    return None


def find_destination():
    if os.path.isdir("/output"):
        return "/output/PREDICTED.json"
    here = os.path.dirname(os.path.abspath(__file__))
    out_dir = os.path.join(here, "output")
    os.makedirs(out_dir, exist_ok=True)
    return os.path.join(out_dir, "PREDICTED.json")


def main():
    source = find_source()
    if source is None:
        print("PREDICTED.json not found at /bot/PREDICTED.json or ./PREDICTED.json",
              file=sys.stderr)
        return 1
    with open(source, "rb") as fh:
        payload = fh.read()
    destination = find_destination()
    with open(destination, "wb") as fh:
        fh.write(payload)
    os.chmod(destination, 0o644)
    print(f"copied {source} -> {destination} ({len(payload)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
