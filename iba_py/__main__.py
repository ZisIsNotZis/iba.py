"""Convert between JSON and DAT files with ``python -m iba_py``."""

import argparse
import json
import os
from pathlib import Path
import tempfile

from .iba import dec, enc


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="python -m iba_py",
        description="Convert .dat to .json or .json to .dat.",
    )
    parser.add_argument("input", type=Path, help="input .dat or .json file")
    parser.add_argument(
        "-o", "--output", type=Path, help="output file (default: append .json or .dat to input)"
    )
    args = parser.parse_args(argv)
    source = args.input
    if source.name.lower().endswith(".dat"):
        to_dat = False
        extension = ".json"
    elif source.name.lower().endswith(".json"):
        to_dat = True
        extension = ".dat"
    else:
        parser.error("input filename must end in .dat or .json")
    output = args.output if args.output is not None else Path(f"{source}{extension}")

    try:
        try:
            same_file = source.samefile(output)
        except FileNotFoundError:
            same_file = False
        if same_file:
            raise ValueError("input and output refer to the same file")

        if to_dat:
            with source.open(encoding="utf-8") as stream:
                data = json.load(stream)
            if not isinstance(data, list) or len(data) != 3:
                raise ValueError("JSON input must be a list of [begin, interval, channels]")
        else:
            with source.open("rb") as stream:
                data = dec(stream)

        # Stage on the same filesystem, and keep the target untouched if conversion fails.
        with tempfile.TemporaryDirectory(dir=output.parent, prefix=".iba-py-") as directory:
            staged = Path(directory) / "output"
            if to_dat:
                with staged.open("wb") as stream:
                    enc(stream, *data)
            else:
                with staged.open("w", encoding="utf-8") as stream:
                    json.dump(data, stream, default=str)
            os.replace(staged, output)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{parser.prog}: {source} -> {output}: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
