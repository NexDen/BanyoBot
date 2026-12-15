#!/usr/bin/env python3
"""
Import map metadata from a data.ppy.sh `performance_*` dump into the
`osu_mapsets` and `osu_maps` tables so the bot doesn't have to look up maps
through the osu!api.

Every performance archive (any mode, top or random) contains the same
`osu_beatmaps.sql` and `osu_beatmapsets.sql` with all ranked, approved,
qualified, and loved maps of all modes. Only those two files are needed, e.g.:

    curl -L https://data.ppy.sh/2026_11_05_performance_mania_top_1000.tar.bz2 \\
        | tar -xjf - --wildcards '*/osu_beatmaps.sql' '*/osu_beatmapsets.sql'

Only the Python standard library is needed. Rows are sent through `psql`, by
default via `docker exec` into the `bathbot-db` container from
docker-compose.yml.

Example:
    python3 scripts/import_map_metadata.py dump/osu_beatmaps.sql dump/osu_beatmapsets.sql

Maps and mapsets that are already stored are left untouched since the bot's
own data from the osu!api is at least as recent as the dump. Running the
script again is safe and only adds what's missing.
"""

import argparse
import re
import shlex
import subprocess
import sys
from datetime import datetime, timezone

DEFAULT_PSQL = "docker exec -i bathbot-db psql -U bathbot -d bathbot"

MYSQL_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "0": "\0", "Z": "\x1a", "b": "\b"}

# Column indices in the dump's tables
MAP_COLUMNS = {
    "map_id": 0,
    "mapset_id": 1,
    "user_id": 2,
    "checksum": 4,
    "version": 5,
    "total_length": 6,
    "hit_length": 7,
    "count_normal": 9,
    "count_slider": 10,
    "count_spinner": 11,
    "hp": 12,
    "cs": 13,
    "od": 14,
    "ar": 15,
    "mode": 16,
    "deleted_at": 26,
    "bpm": 27,
}

MAPSET_COLUMNS = {
    "mapset_id": 0,
    "user_id": 1,
    "artist": 3,
    "title": 5,
    "creator": 7,
    "source": 8,
    "tags": 9,
    "video": 10,
    "storyboard": 11,
    "bpm": 13,
    "approved": 15,
    "approved_date": 17,
    "genre_id": 25,
    "language_id": 26,
    "cover_updated_at": 39,
    "deleted_at": 42,
}


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[1])
    parser.add_argument("beatmaps", help="path to osu_beatmaps.sql")
    parser.add_argument("beatmapsets", help="path to osu_beatmapsets.sql")
    parser.add_argument(
        "--psql",
        default=DEFAULT_PSQL,
        help=f"command that runs psql against the bot's database (default: {DEFAULT_PSQL!r})",
    )

    return parser.parse_args()


def read_rows(path, table):
    """Yield the rows of `INSERT INTO table VALUES (...),(...);` statements
    from a mysqldump file as lists of strings, with NULL as None."""

    prefix = f"INSERT INTO `{table}` VALUES "

    with open(path, encoding="utf-8", errors="replace") as file:
        for line in file:
            if line.startswith(prefix):
                yield from parse_values(line, len(prefix))


def parse_values(line, i):
    n = len(line)

    while i < n:
        if line[i] != "(":
            i += 1
            continue

        i += 1
        row = []

        while True:
            if line.startswith("_binary '", i):
                i += len("_binary ")

            if line[i] == "'":
                i += 1
                buf = []

                while True:
                    c = line[i]

                    if c == "\\":
                        escaped = line[i + 1]
                        buf.append(MYSQL_ESCAPES.get(escaped, escaped))
                        i += 2
                    elif c == "'" and line[i + 1] == "'":
                        buf.append("'")
                        i += 2
                    elif c == "'":
                        i += 1
                        break
                    else:
                        buf.append(c)
                        i += 1

                row.append("".join(buf))
            else:
                end = i

                while line[end] not in ",)":
                    end += 1

                token = line[i:end]
                row.append(None if token == "NULL" else token)
                i = end

            if line[i] == ",":
                i += 1
            else:
                i += 1
                break

        yield row


def utc(timestamp):
    return None if timestamp is None else f"{timestamp}+00"


def cover_urls(mapset_id, cover_updated_at):
    base = f"https://assets.ppy.sh/beatmaps/{mapset_id}/covers"

    if cover_updated_at is None:
        suffix = ""
    else:
        updated_at = datetime.strptime(cover_updated_at, "%Y-%m-%d %H:%M:%S")
        suffix = f"?{int(updated_at.replace(tzinfo=timezone.utc).timestamp())}"

    return f"{base}/list.jpg{suffix}", f"{base}/cover.jpg{suffix}"


def mapset_rows(path):
    c = MAPSET_COLUMNS

    for row in read_rows(path, "osu_beatmapsets"):
        if row[c["deleted_at"]] is not None:
            continue

        mapset_id = row[c["mapset_id"]]
        thumbnail, cover = cover_urls(mapset_id, row[c["cover_updated_at"]])

        yield [
            mapset_id,
            row[c["user_id"]],
            row[c["artist"]][:80],
            row[c["title"]][:80],
            row[c["creator"]][:80],
            row[c["source"]][:200],
            row[c["tags"]][:1000],
            row[c["video"]] != "0",
            row[c["storyboard"]] != "0",
            row[c["bpm"]],
            row[c["approved"]],
            utc(row[c["approved_date"]]),
            row[c["genre_id"]],
            row[c["language_id"]],
            thumbnail,
            cover,
        ]


def map_rows(path, mapset_ids):
    c = MAP_COLUMNS

    for row in read_rows(path, "osu_beatmaps"):
        if row[c["deleted_at"]] is not None or row[c["checksum"]] is None:
            continue

        # Without its mapset, the bot would not find the map anyway
        if row[c["mapset_id"]] not in mapset_ids:
            continue

        yield [
            row[c["map_id"]],
            row[c["mapset_id"]],
            row[c["user_id"]],
            row[c["checksum"]],
            row[c["version"]][:90],
            row[c["total_length"]],
            row[c["hit_length"]],
            row[c["count_normal"]],
            row[c["count_slider"]],
            row[c["count_spinner"]],
            row[c["hp"]],
            row[c["cs"]],
            row[c["od"]],
            row[c["ar"]],
            row[c["bpm"]],
            row[c["mode"]],
        ]


def to_csv(rows):
    """CSV for Postgres' COPY: strings are always quoted so that empty strings
    stay empty strings while None (unquoted empty) becomes NULL."""

    def field(value):
        if value is None:
            return ""
        if value is True:
            return "t"
        if value is False:
            return "f"

        return '"' + str(value).replace('"', '""') + '"'

    lines = (",".join(field(value) for value in row) for row in rows)

    return ("\n".join(lines) + "\n").encode("utf-8")


def copy_into(psql, table, columns, conflict, rows):
    """Insert rows into a table in a single transaction and return the
    amount of inserted rows."""

    column_list = ", ".join(columns)

    statements = [
        "BEGIN",
        f"CREATE TEMP TABLE import_staging ON COMMIT DROP AS SELECT {column_list} FROM {table} LIMIT 0",
        rf"\copy import_staging FROM pstdin WITH (FORMAT csv)",
        f"INSERT INTO {table} ({column_list}) SELECT {column_list} FROM import_staging "
        f"ON CONFLICT ({conflict}) DO NOTHING",
        "COMMIT",
    ]

    cmd = psql + ["-X", "-v", "ON_ERROR_STOP=1"]

    for statement in statements:
        cmd += ["-c", statement]

    result = subprocess.run(cmd, input=to_csv(rows), capture_output=True)

    if result.returncode != 0:
        sys.stderr.write(result.stderr.decode(errors="replace"))
        raise SystemExit(f"psql failed with exit code {result.returncode}")

    match = re.search(rb"^INSERT 0 (\d+)$", result.stdout, re.MULTILINE)

    return int(match.group(1)) if match else 0


def main():
    args = parse_args()
    psql = shlex.split(args.psql)

    print("Reading mapsets...")
    mapsets = list(mapset_rows(args.beatmapsets))
    mapset_ids = {row[0] for row in mapsets}

    print("Reading maps...")
    maps = list(map_rows(args.beatmaps, mapset_ids))

    if not mapsets or not maps:
        raise SystemExit("No mapsets or maps found; are these the right files?")

    print(f"Importing {len(mapsets)} mapsets...")
    inserted_mapsets = copy_into(
        psql,
        "osu_mapsets",
        [
            "mapset_id", "user_id", "artist", "title", "creator", "source",
            "tags", "video", "storyboard", "bpm", "rank_status", "ranked_date",
            "genre_id", "language_id", "thumbnail", "cover",
        ],
        "mapset_id",
        mapsets,
    )

    print(f"Importing {len(maps)} maps...")
    inserted_maps = copy_into(
        psql,
        "osu_maps",
        [
            "map_id", "mapset_id", "user_id", "checksum", "map_version",
            "seconds_total", "seconds_drain", "count_circles", "count_sliders",
            "count_spinners", "hp", "cs", "od", "ar", "bpm", "gamemode",
        ],
        "map_id",
        maps,
    )

    print(
        f"Done: {inserted_mapsets} mapsets and {inserted_maps} maps written, "
        f"{len(mapsets) - inserted_mapsets} mapsets and {len(maps) - inserted_maps} maps "
        "were already stored"
    )


if __name__ == "__main__":
    main()
