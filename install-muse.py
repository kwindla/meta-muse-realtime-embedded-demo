"""Install the access-controlled Muse modules using an authenticated GitHub CLI."""

import hashlib
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REVISION = "88cfb5de0eed433e992955d1c9fd9f2bc0adbae3"
FILES = [
    (
        "src/pipecat/services/meta/realtime/__init__.py",
        "vendor/meta_realtime/__init__.py",
        "d1b68c7b0dffd3a196a934dbc1bc7644333b3e818edd0a04c7169ac9d32411e0",
    ),
    (
        "src/pipecat/services/meta/realtime/events.py",
        "vendor/meta_realtime/events.py",
        "b8c40365f8e9b1e6d04c180b18d779b741d5dbe2fca51b71c440944b9757da93",
    ),
    (
        "src/pipecat/services/meta/realtime/llm.py",
        "vendor/meta_realtime/llm.py",
        "3651b4094674c0ed9d079cd339d43eff333179c85e00d0167a5b12027b222ae6",
    ),
    (
        "src/pipecat/adapters/llm/services/meta_realtime_adapter.py",
        "vendor/meta_realtime/adapter.py",
        "43cbfd8d178f83eac2e561a30988fdf3a4c8d23d0bb7f6af8e8c1adc94615f0c",
    ),
    (
        "tests/meta_realtime_peer.py",
        "tests/meta_realtime_peer.py",
        "123cb81246e026077477565ece7626bd406d5fb417e5e789bdb1376b449597de",
    ),
]


def main():
    """Verify the source bytes before installing any module."""
    build = ROOT / ".build"
    build.mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=build) as temp:
        for source, destination, digest in FILES:
            path = f"repos/pipecat-ai/pipecat-internal/contents/{source}?ref={REVISION}"
            data = subprocess.check_output(
                ["gh", "api", "-H", "Accept: application/vnd.github.raw+json", path]
            )
            if hashlib.sha256(data).hexdigest() != digest:
                raise SystemExit(f"Unexpected source digest for {source}")
            text = (
                data.decode()
                .replace("pipecat.services.meta.realtime", "vendor.meta_realtime")
                .replace(
                    "pipecat.adapters.llm.services.meta_realtime_adapter",
                    "vendor.meta_realtime.adapter",
                )
            )
            (Path(temp) / Path(destination).name).write_text(text)
        for _, destination, _ in FILES:
            target = ROOT / destination
            target.parent.mkdir(parents=True, exist_ok=True)
            (Path(temp) / target.name).replace(target)
    print("Muse service and local test peer installed.")


if __name__ == "__main__":
    main()
