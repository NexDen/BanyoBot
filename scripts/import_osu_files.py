#!/usr/bin/env python3
"""
Import .osu files from a data.ppy.sh `osu_files` dump into the
`osu_map_file_content` table so the bot doesn't have to download them.

The dump must be extracted first; it's a flat folder of `<map_id>.osu` files.

Only the Python standard library is needed. Rows are sent through `psql`, by
default via `docker exec` into the `bathbot-db` container from
docker-compose.yml.

Examples:
    python3 scripts/import_osu_files.py ~/2026_11_05_osu_files
    python3 scripts/import_osu_files.py ./dump --psql "psql postgres://bathbot:bathbot@127.0.0.1:2345/bathbot"
Maps that are already stored are left untouched unless --overwrite is given,
since the bot's own downloads are at least as recent as the dump. Running the
script again is safe and only adds what's missing.
"""

import argparse
import os
import re
import shlex
import subprocess
import sys
import time

DEFAULT_PSQL = "docker exec -i bathbot-db psql -U bathbot -d bathbot"
FILE_NAME = re.compile(r"^(\d+)\.osu$")
HEADER = b"osu file format"
UTF8_BOM = b"\xef\xbb\xbf"
I32_MAX = 2**31 - 1


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[1])
    parser.add_argument("directory", help="extracted osu_files dump folder")
    parser.add_argument(
        "--psql",
        default=DEFAULT_PSQL,
        help=f"command that runs psql against the bot's database (default: {DEFAULT_PSQL!r})",
    )
    parser.add_argument(
        "--batch-mb",
        type=int,
        default=64,
        help="raw file megabytes sent per transaction (default: 64)",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="replace content of maps that are already stored",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="only import this many files, e.g. for a test run",
    )

    return parser.parse_args()


def collect_files(directory, limit):
    files = []

    with os.scandir(directory) as entries:
        for entry in entries:
            match = FILE_NAME.match(entry.name)

            if match is None or not entry.is_file():
                continue

            map_id = int(match.group(1))

            if 0 < map_id <= I32_MAX:
                files.append((map_id, entry.path))

    files.sort()

    if limit is not None:
        files = files[:limit]

    return files


def is_valid(content):
    if content.startswith(UTF8_BOM):
        content = content[len(UTF8_BOM):]

    return content.lstrip().startswith(HEADER)


def run_batch(psql, rows, overwrite):
    """Insert one batch of (map_id, content) in a single transaction.

    Returns the number of inserted or updated rows."""

    if overwrite:
        conflict = "UPDATE SET content = EXCLUDED.content"
    else:
        conflict = "NOTHING"

    statements = [
        "BEGIN",
        "CREATE TEMP TABLE import_staging (map_id INT4, content BYTEA) ON COMMIT DROP",
        r"\copy import_staging FROM pstdin WITH (FORMAT csv)",
        "INSERT INTO osu_map_file_content (map_id, content) "
        "SELECT map_id, content FROM import_staging "
        f"ON CONFLICT (map_id) DO {conflict}",
        "COMMIT",
    ]

    cmd = psql + ["-X", "-v", "ON_ERROR_STOP=1"]

    for statement in statements:
        cmd += ["-c", statement]

    # CSV doesn't treat backslashes specially so `\x<hex>` arrives as-is
    # and Postgres parses it as bytea in hex format.
    data = b"".join(
        b"%d,\\x%s\n" % (map_id, content.hex().encode("ascii"))
        for map_id, content in rows
    )

    result = subprocess.run(cmd, input=data, capture_output=True)

    if result.returncode != 0:
        sys.stderr.write(result.stderr.decode(errors="replace"))
        raise SystemExit(f"psql failed with exit code {result.returncode}")

    match = re.search(rb"^INSERT 0 (\d+)$", result.stdout, re.MULTILINE)

    return int(match.group(1)) if match else 0


def main():
    args = parse_args()
    psql = shlex.split(args.psql)
    batch_bytes = args.batch_mb * 1024 * 1024

    files = collect_files(args.directory, args.limit)

    if not files:
        raise SystemExit(f"No <map_id>.osu files found in {args.directory}")

    print(f"Found {len(files)} files, importing...")

    start = time.monotonic()
    inserted = 0
    skipped = []
    batch = []
    size = 0
    done = 0

    def flush():
        nonlocal inserted, batch, size

        if batch:
            inserted += run_batch(psql, batch, args.overwrite)
            batch = []
            size = 0

        elapsed = time.monotonic() - start
        print(
            f"  {done}/{len(files)} files read, {inserted} rows written ({elapsed:.0f}s)",
            flush=True,
        )

    for map_id, path in files:
        with open(path, "rb") as file:
            content = file.read()

        done += 1

        if not is_valid(content):
            skipped.append(map_id)
            continue

        batch.append((map_id, content))
        size += len(content)

        if size >= batch_bytes:
            flush()

    flush()

    already_stored = len(files) - len(skipped) - inserted
    print(f"Done: {inserted} written, {already_stored} already stored, {len(skipped)} invalid")

    if skipped:
        shown = ", ".join(str(map_id) for map_id in skipped[:20])
        more = f" and {len(skipped) - 20} more" if len(skipped) > 20 else ""
        print(f"Invalid files (not imported): {shown}{more}")


if __name__ == "__main__":
    main()
