"""Export just the two pinned clients from a local reference checkout."""

import argparse
import io
import re
import subprocess
import tarfile
from pathlib import Path
from urllib.parse import urlsplit

REF = "fcd509b37fed4adba1c888fa7766b25bc22f070e"
DEST = Path(__file__).resolve().parents[1] / ".clients"


def origin(value):
    p = urlsplit(value)
    if (
        p.scheme not in ("http", "https")
        or not re.fullmatch(r"[a-zA-Z0-9.-]+(:[0-9]+)?", p.netloc)
        or p.path.strip("/")
        or p.query
        or p.fragment
    ):
        raise argparse.ArgumentTypeError("需要完整的 http(s) 服务地址，例如 http://127.0.0.1:8900")
    return value.rstrip("/")


def prepare(source, api, android_api):
    export = subprocess.run(
        ["git", "-C", str(source), "archive", "--format=tar", REF, "frontend", "android-native"],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    )
    with tarfile.open(fileobj=io.BytesIO(export.stdout)) as tar:
        for member in tar:
            if member.name.startswith(("frontend/android/", "frontend/ios/")) or not member.isfile():
                continue
            target = DEST / member.name
            if not target.resolve().is_relative_to(DEST.resolve()):
                raise ValueError(member.name)
            if target.is_file() and member.name not in (
                "frontend/vite.config.ts",
                "android-native/app/build.gradle",
            ):
                continue
            content = tar.extractfile(member).read()
            if member.name == "frontend/vite.config.ts":
                content = content.replace(b"http://localhost:8080", api.encode()).replace(
                    b"defineConfig({", b"defineConfig({ base: './',"
                )
            elif member.name == "android-native/app/build.gradle":
                content = re.sub(
                    rb"http://[0-9.]+:8080/api/v1", android_api.encode() + b"/api/v1", content
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            if member.mode & 0o111:
                target.chmod(0o755)
    print(
        f"React {DEST / 'frontend'} -> {api}\nAndroid {DEST / 'android-native'} -> {android_api}/api/v1"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("../project01"))
    parser.add_argument("--api", type=origin, default="http://127.0.0.1:8900")
    parser.add_argument("--android-api", type=origin, default="http://10.0.2.2:8900")
    args = parser.parse_args()
    prepare(args.source, args.api, args.android_api)
