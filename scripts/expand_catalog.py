"""Stage verified local reference assets and import new IDs only."""

import argparse
import json
import sys
import tempfile
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.import_catalog import run
from app import storage
from app.db import SessionLocal
from app.models import Product


def stage(db, source, scratch, destination):
    source = source.resolve()
    seen = set()
    skipped = 0
    for path in sorted(source.glob("*/data/*.json")):
        r = json.loads(path.read_text(encoding="utf-8-sig"))
        pid = r["product_id"]
        if pid in seen:
            raise ValueError("Duplicate product " + pid)
        seen.add(pid)
        if db.get(Product, pid):
            skipped += 1
            continue
        image = (source / r["image_path"].replace("\\", "/")).resolve()
        if not image.is_relative_to(source):
            raise ValueError("Invalid asset path")
        raw = image.read_bytes()
        with Image.open(image) as im:
            ext = {"WEBP": "webp", "JPEG": "jpg", "PNG": "png"}[im.format]
            im.verify()
        rel = Path("reference/images") / (path.stem + "." + ext)
        target = destination / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if target.read_bytes() != raw:
                raise ValueError("Refusing to overwrite " + str(target))
        else:
            with target.open("xb") as out:
                out.write(raw)
        r["image_path"] = rel.as_posix()
        data = scratch / "reference" / "data" / path.name
        data.parent.mkdir(parents=True, exist_ok=True)
        if data.exists():
            raise ValueError("Duplicate filename")
        data.write_text(json.dumps(r, ensure_ascii=False), encoding="utf8")
    if not seen:
        raise ValueError("No */data/*.json records")
    return len(seen) - skipped, skipped


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path)
    cli.add_argument("--stock", type=int, default=30, help="Demo inventory per new SKU")
    args = cli.parse_args()
    if args.stock < 0:
        cli.error("Negative inventory")
    with SessionLocal() as db, tempfile.TemporaryDirectory() as tmp:
        added, existing = stage(db, args.source, Path(tmp), storage.DATASET)
        result = run(db, Path(tmp), initial_stock=args.stock, append_only=True) if added else {}
        print(dict(result, skipped=existing))


if __name__ == "__main__":
    main()
