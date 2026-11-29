"""Download and verify the exact MapLibre browser build used by RamHub Parking.

The source is the official MapLibre GL JS v5.24.0 GitHub release.
The SHA-256 below is from the immutable release asset metadata.
Run once from the repository root; commit the resulting assets.
"""

from hashlib import sha256
from io import BytesIO
from pathlib import Path
from urllib.request import Request, urlopen
from zipfile import ZipFile

VERSION = "5.24.0"
URL = f"https://github.com/maplibre/maplibre-gl-js/releases/download/v{VERSION}/dist.zip"
EXPECTED_ZIP_SHA256 = "edcc812e8334825d91cd97b54c3953e361cfbf6c8f37f0b01312181a855522e6"
DEST = Path(__file__).resolve().parents[1] / "static" / "parking" / "vendor"


def main():
    request = Request(URL, headers={"User-Agent": "RamHub-PR50-vendor/1.0"})
    with urlopen(request, timeout=90) as response:
        archive = response.read(20_000_000)
    digest = sha256(archive).hexdigest()
    if digest != EXPECTED_ZIP_SHA256:
        raise ValueError("MapLibre archive checksum mismatch; vendor assets NOT updated")
    with ZipFile(BytesIO(archive)) as files:
        by_name = files.namelist()
        assets = {}
        for filename, minimum in (("maplibre-gl.js", 200_000), ("maplibre-gl.css", 5_000)):
            matches = [
                name for name in by_name if name == filename or name.endswith("/" + filename)
            ]
            if len(matches) != 1:
                raise ValueError(
                    f"Expected exactly one {filename} in release, found {len(matches)}"
                )
            content = files.read(matches[0])
            if len(content) < minimum or len(content) > 12_000_000:
                raise ValueError(f"Unexpected {filename} size: {len(content)}")
            assets[filename] = content
    DEST.mkdir(parents=True, exist_ok=True)
    for filename, content in assets.items():
        path = DEST / filename
        path.write_bytes(content)
        print(f"{path}: {len(content)} bytes SHA256={sha256(content).hexdigest()}")


if __name__ == "__main__":
    main()
