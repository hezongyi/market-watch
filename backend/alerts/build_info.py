"""Identity of this installed artifact. Never inspect runtime Git or environment."""

import json
import re
from datetime import datetime
from importlib.resources import files


def normalize(value):
    value = value if isinstance(value, dict) else {}
    sha = value.get("source_sha")
    sha = sha if isinstance(sha, str) and re.fullmatch(r"[a-f0-9]{40}", sha) else None
    dirty = value.get("dirty") if type(value.get("dirty")) is bool else None
    tag = value.get("source_tag")
    tag = tag if sha and dirty is False and isinstance(tag, str) and re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}", tag) else None
    built = value.get("built_at")
    try:
        moment = datetime.fromisoformat(built)
        if moment.utcoffset() is None or moment.utcoffset().total_seconds() != 0:
            built = None
    except (TypeError, ValueError):
        built = None
    return {"source_sha": sha, "source_tag": tag, "dirty": dirty, "built_at": built}


def read():
    try:
        return normalize(json.loads(files("alerts").joinpath("_build_info.json").read_text()))
    except (OSError, ValueError):
        return normalize(None)


def version(build):
    return build["source_tag"] or (
        build["source_sha"][:12] + ("+dirty" if build["dirty"] else "")
        if build["source_sha"] else None)


if __name__ == "__main__":
    import os
    import sys
    from pathlib import Path

    Path(sys.argv[1]).write_text(json.dumps(normalize(json.loads(
        os.environ.get("MW_BUILD_INFO", "{}")))) + "\n")
