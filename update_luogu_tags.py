"""Refresh the local index of public Luogu algorithm tags."""

import gzip
import json
import os
import sys
import tempfile
from pathlib import Path

import requests

EXPORT = "https://cdn.luogu.com.cn/problemset-open/latest.ndjson.gz"
TAGS = "https://www.luogu.com.cn/_lfe/tags"
HEADERS = {"Accept": "application/json", "User-Agent": "OJProfile/1.0 (public user statistics)"}


def update(destination):
    response = requests.get(TAGS, headers=HEADERS, timeout=(8, 25))
    response.raise_for_status()
    algorithm_tags = {tag["name"] for tag in response.json()["tags"] if tag["type"] == 2}
    index = {}
    with requests.get(EXPORT, stream=True, timeout=(8, 30)) as response:
        response.raise_for_status()
        with gzip.GzipFile(fileobj=response.raw) as catalog:
            for line in catalog:
                if not line.strip():
                    continue
                problem = json.loads(line)
                index[problem["pid"]] = {
                    "tags": sorted(algorithm_tags.intersection(problem.get("tags") or [])),
                    "difficulty": problem.get("difficulty"),
                    "title": problem.get("title"),
                }
    if not index.get("P1001", {}).get("tags") or len(index) < 1000:
        raise ValueError("The public problem export is incomplete")
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent,
                                     delete=False) as output:
        json.dump(index, output, ensure_ascii=False, separators=(",", ":"))
    os.chmod(output.name, 0o644)
    os.replace(output.name, destination)
    print(f"Indexed {len(index)} Luogu problems")


if __name__ == "__main__":
    update(Path(sys.argv[1]))
