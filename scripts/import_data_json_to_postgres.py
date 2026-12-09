#!/usr/bin/env python3
"""Safe data.json -> isolated Neon test PostgreSQL importer. Dry-run is the default."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import psycopg
from psycopg.rows import dict_row


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", default="data.json")
    parser.add_argument("--apply", action="store_true", help="write to the isolated Neon test DB")
    args = parser.parse_args()

    dsn = os.getenv("TEST_DATABASE_URL", "").strip()
    if not dsn:
        print("ERROR: TEST_DATABASE_URL is required; DATABASE_URL is never read.")
        return 2

    data_path = Path(args.file)
    if not data_path.is_file():
        print(f"ERROR: data file not found: {data_path}")
        return 2

    payload = json.loads(data_path.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, dict):
        print("ERROR: data.json top level must be an object.")
        return 2

    categories = payload.get("categories", [])
    groups = payload.get("groups", [])
    if not isinstance(categories, list) or not isinstance(groups, list):
        print("ERROR: categories and groups must be lists.")
        return 2

    parsed = []
    seen_ids = set()
    category_names = []
    for raw_name in categories:
        name = str(raw_name or "").strip()
        if name and name not in category_names:
            category_names.append(name)

    missing_id_count = 0
    for index, item in enumerate(groups, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"group #{index} is not an object")

        raw_id = item.get("id", item.get("directory_id"))
        if raw_id in (None, ""):
            directory_id = None
            missing_id_count += 1
        else:
            try:
                directory_id = int(raw_id)
            except (TypeError, ValueError):
                raise ValueError(f"group #{index} has invalid legacy ID: {raw_id!r}")
            if directory_id in seen_ids:
                raise ValueError(f"duplicate legacy resource ID: {directory_id}")
            seen_ids.add(directory_id)

        category = str(item.get("category") or "未分类").strip() or "未分类"
        if category not in category_names:
            category_names.append(category)

        parsed_item = {
            "directory_id": directory_id,
            "category": category,
            "name": str(item.get("name") or item.get("title") or "").strip(),
            "link": str(item.get("link") or item.get("url") or "").strip(),
            "description": str(item.get("description") or "").strip(),
        }
        if not parsed_item["name"] or not parsed_item["link"]:
            raise ValueError(f"group #{index} has empty name or link")
        parsed.append(parsed_item)

    print(f"Mode: {'APPLY' if args.apply else 'DRY RUN'}")
    print(f"Categories discovered: {len(category_names)}; resources: {len(parsed)}")
    print(f"Resources without legacy ID: {missing_id_count}")
    if missing_id_count:
        print("Note: records without IDs will keep directory_id=NULL; no IDs are invented.")

    with psycopg.connect(dsn, connect_timeout=15, row_factory=dict_row) as conn:
        if "neon.tech" not in (conn.info.host or "").lower() or conn.info.dbname != "neondb":
            print("STOP: only the Neon database named neondb is allowed.")
            conn.rollback()
            return 2

        existing_categories = {
            row["name"]: row["id"]
            for row in conn.execute("SELECT id,name FROM categories").fetchall()
        }
        category_ids = dict(existing_categories)

        if args.apply:
            for name in category_names:
                if name not in category_ids:
                    row = conn.execute(
                        "INSERT INTO categories(name) VALUES (%s) RETURNING id", (name,)
                    ).fetchone()
                    category_ids[name] = row["id"]

        conflicts = []
        inserts = []
        already_matching = 0
        for item in parsed:
            if item["directory_id"] is not None:
                found = conn.execute(
                    """SELECT id,directory_id,name,link,description,category_id
                       FROM resources WHERE directory_id=%s""",
                    (item["directory_id"],),
                ).fetchone()
            else:
                found = conn.execute(
                    """SELECT id,directory_id,name,link,description,category_id
                       FROM resources WHERE directory_id IS NULL AND name=%s AND link=%s
                       ORDER BY id LIMIT 1""",
                    (item["name"], item["link"]),
                ).fetchone()

            if found:
                cat_id = category_ids.get(item["category"])
                if (found["name"], found["link"], found["description"]) != (
                    item["name"], item["link"], item["description"]
                ):
                    conflicts.append((item["directory_id"], found["name"], item["name"]))
                elif cat_id is not None and found["category_id"] != cat_id:
                    conflicts.append((item["directory_id"], "category mismatch", item["category"]))
                else:
                    already_matching += 1
            else:
                inserts.append(item)

        if conflicts:
            print("ABORT: conflicts detected; transaction rolled back.")
            for conflict in conflicts:
                print("CONFLICT:", conflict)
            conn.rollback()
            return 3

        print(f"Already present and matching: {already_matching}")
        print(f"Would import: {len(inserts)}")
        if not args.apply:
            conn.rollback()
            print("Dry-run complete. No data was changed.")
            return 0

        for item in inserts:
            cat_id = category_ids[item["category"]]
            conn.execute(
                """INSERT INTO resources
                   (category_id,name,link,description,status,directory_id,submitted_source)
                   VALUES (%s,%s,%s,%s,'approved',%s,'data.json_import')""",
                (cat_id, item["name"], item["link"], item["description"], item["directory_id"]),
            )

        conn.commit()
        print("Import committed to TEST_DATABASE_URL only.")
        print("Legacy IDs were preserved when present; missing IDs were left NULL.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
