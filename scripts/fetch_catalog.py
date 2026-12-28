"""Fetch the pinned upstream catalogue on demand. No account or database access."""

import argparse
import hashlib
import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

import httpx

REV = "fcd509b37fed4adba1c888fa7766b25bc22f070e"
URL = f"https://codeload.github.com/LYP-leo/xzxg-shop/zip/{REV}"
DIGEST = "527735866de16f9d77468003423381e17416637a3a7f873d6d2fee2d8bcd9dcd"


def fingerprint(folder):
    h = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        h.update(path.relative_to(folder).as_posix().encode())
        data = path.read_bytes()
        if path.suffix == ".json":
            data = data.replace(b"\r\n", b"\n")
        h.update(hashlib.sha256(data).digest())
    return h.hexdigest()


def fetch(dest):
    if dest.exists():
        if fingerprint(dest) == DIGEST:
            return
        raise ValueError("目标目录已有其他数据，请换一个新目录")
    dest.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        archive = Path(tmp) / "source.zip"
        folder = Path(tmp) / "catalog"
        with httpx.stream("GET", URL, timeout=90) as response, archive.open("wb") as out:
            response.raise_for_status()
            for part in response.iter_bytes():
                if out.tell() + len(part) > 512 * 1024**2:
                    raise ValueError("压缩包过大")
                out.write(part)
        size = 0
        with zipfile.ZipFile(archive) as z:
            for entry in z.infolist():
                parts = PurePosixPath(entry.filename).parts
                if (
                    len(parts) != 7
                    or parts[1:4] != ("quality", "data", "ecommerce_agent_dataset")
                    or entry.is_dir()
                ):
                    continue
                if any(x in (".", "..") or "\\" in x or ":" in x for x in parts):
                    raise ValueError("异常归档路径")
                size += entry.file_size
                if size > 64 * 1024**2:
                    raise ValueError("数据集过大")
                target = folder.joinpath(*parts[4:])
                target.parent.mkdir(exist_ok=True, parents=True)
                with z.open(entry) as src, target.open("xb") as out:
                    shutil.copyfileobj(src, out)
        if fingerprint(folder) != DIGEST:
            raise ValueError("数据集与固定版本不一致")
        folder.rename(dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, nargs="?", default=Path("local-data/reference-source"))
    directory = parser.parse_args().destination
    fetch(directory)
    print(directory)
