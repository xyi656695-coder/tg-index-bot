#!/usr/bin/env python3
"""Safe data.json -> PostgreSQL importer. Dry-run is the default; --apply is required to write."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import sys
import psycopg
from psycopg.rows import dict_row

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", default="data.json")
    parser.add_argument("--apply", action="store_true", help="write after explicit review; default is dry-run")
    args = parser.parse_args()

    dsn = os.getenv("TEST_DATABASE_URL", "").strip()
    if not dsn:
        print("ERROR: TEST_DATABASE_URL is required. This importer intentionally does not read DATABASE_URL.")
        return 2

    payload = json.loads(Path(args.file).read_text(encoding="utf-8"))
    categories = payload.get("categories", [])
    groups = payload.get("groups", [])
    if not isinstance(categories, list) or not isinstance(groups, list):
        print("ERROR: data.json must contain categories[] and groups[].")
        return 2

    parsed = []
    seen_ids = set()
    for item in groups:
        directory_id = int(item["id"])
        if directory_id in seen_ids:
            raise ValueError(f"duplicate legacy resource ID: {directory_id}")
        seen_ids.add(directory_id)
        parsed.append({
            "directory_id": directory_id,
            "category": str(item.get("category") or "未分类").strip(),
            "name": str(item.get("name") or "").strip(),
            "link": str(item.get("link") or "").strip(),
            "description": str(item.get("description") or "").strip(),
        })
        if not parsed[-1]["name"] or not parsed[-1]["link"]:
            raise ValueError(f"resource {directory_id} has empty name or link")

    print(f"Mode: {'APPLY' if args.apply else 'DRY RUN'}")
    print(f"Categories: {len(categories)}; resources: {len(parsed)}")
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        existing_categories = {
            row["name"]: row["id"]
            for row in conn.execute("SELECT id,name FROM categories").fetchall()
        }
        category_ids = {}
        for name in categories:
            name = str(name).strip()
            if not name:
                continue
            if name in existing_categories:
                category_ids[name] = existing_categories[name]
            elif args.apply:
                row = conn.execute(
                    "INSERT INTO categories(name) VALUES (%s) RETURNING id", (name,)
                ).fetchone()
                category_ids[name] = row["id"]
            else:
                category_ids[name] = None

        conflicts = []
        inserts = []
        for item in parsed:
            found = conn.execute(
                """SELECT id,directory_id,name,link,description,category_id,status
                   FROM resources WHERE directory_id=%s""",
                (item["directory_id"],),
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
                inserts.append(item)

        if conflicts:
            print("ABORT: existing directory_id conflicts detected; no writes committed.")
            for conflict in conflicts:
                print("CONFLICT:", conflict)
            conn.rollback()
            return 3

        print(f"Already present and matching: {len(parsed) - len(inserts)}")
        print(f"Would import: {len(inserts)}")
        if not args.apply:
            conn.rollback()
            print("Dry-run complete. No data was changed.")
            return 0

        for item in inserts:
            cat_id = category_ids.get(item["category"])
            if cat_id is None:
                row = conn.execute(
                    "SELECT id FROM categories WHERE name=%s", (item["category"],)
                ).fetchone()
                if row:
                    cat_id = row["id"]
                else:
                    cat_id = conn.execute(
                        "INSERT INTO categories(name) VALUES (%s) RETURNING id",
                        (item["category"],),
                    ).fetchone()["id"]
            conn.execute(
                """INSERT INTO resources
                   (category_id,name,link,description,status,directory_id,submitted_source)
                   VALUES (%s,%s,%s,%s,'approved',%s,'data.json_import')""",
                (cat_id,item["name"],item["link"],item["description"],item["directory_id"]),
            )
        conn.commit()
        print("Import committed to TEST_DATABASE_URL only.")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
