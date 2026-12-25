#!/usr/bin/env python3
"""Safely unpack the fixed three-file Android phone receipt bundle."""
from __future__ import annotations

import argparse
import shutil
import tempfile
import zipfile
from pathlib import Path

MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
MAX_TOTAL_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
MAX_ENTRY_BYTES = 100 * 1024 * 1024
EXPECTED = {
    "receipt.json": "receipt.json",
    "candidate.yaml": "subscription.yaml",
    "manifest.json": "manifest.json",
}
BUFFER_SIZE = 64 * 1024


def unpack_bundle(archive: Path, destination: Path) -> dict[str, Path]:
    if not archive.is_file():
        raise ValueError("Receipt bundle does not exist")
    if archive.stat().st_size <= 0 or archive.stat().st_size > MAX_ARCHIVE_BYTES:
        raise ValueError("Receipt bundle exceeds the compressed-size limit")

    destination = destination.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() and any(destination.iterdir()):
        raise ValueError("Destination directory must be empty")

    with zipfile.ZipFile(archive, "r") as bundle:
        entries = bundle.infolist()
        names = [entry.filename for entry in entries]
        if len(entries) != len(EXPECTED) or set(names) != set(EXPECTED):
            raise ValueError("Bundle must contain exactly receipt.json, candidate.yaml, and manifest.json")
        if len(set(names)) != len(names):
            raise ValueError("Bundle contains duplicate entries")

        total_declared = 0
        for entry in entries:
            if entry.is_dir() or entry.filename.startswith(("/", "\\\\")):
                raise ValueError("Directories and absolute paths are not allowed in receipt bundles")
            if "\\\\" in entry.filename or ".." in Path(entry.filename).parts:
                raise ValueError("Unsafe receipt bundle entry path")
            if entry.file_size < 0 or entry.file_size > MAX_ENTRY_BYTES:
                raise ValueError("Receipt bundle entry exceeds the per-file limit")
            total_declared += entry.file_size
            if total_declared > MAX_TOTAL_UNCOMPRESSED_BYTES:
                raise ValueError("Receipt bundle exceeds the total expanded-size limit")
            if entry.file_size > 0 and entry.compress_size == 0:
                raise ValueError("Invalid compressed entry size")
            if entry.compress_size > 0 and entry.file_size / entry.compress_size > 200:
                raise ValueError("Receipt bundle compression ratio exceeds the safety limit")

        temporary_parent = destination.parent
        with tempfile.TemporaryDirectory(prefix="receipt-bundle-", dir=temporary_parent) as temp_name:
            temp_dir = Path(temp_name)
            extracted: dict[str, Path] = {}
            total_actual = 0
            for entry in entries:
                target = temp_dir / EXPECTED[entry.filename]
                actual = 0
                with bundle.open(entry, "r") as source, target.open("wb") as output:
                    while True:
                        chunk = source.read(BUFFER_SIZE)
                        if not chunk:
                            break
                        actual += len(chunk)
                        total_actual += len(chunk)
                        if actual > MAX_ENTRY_BYTES or total_actual > MAX_TOTAL_UNCOMPRESSED_BYTES:
                            raise ValueError("Receipt bundle expanded beyond the safety limit")
                        output.write(chunk)
                if actual != entry.file_size:
                    raise ValueError("Receipt bundle entry size does not match its ZIP metadata")
                extracted[entry.filename] = target

            destination.mkdir(parents=True, exist_ok=True)
            result: dict[str, Path] = {}
            for name, target_name in EXPECTED.items():
                final_path = destination / target_name
                shutil.copyfile(extracted[name], final_path)
                result[name] = final_path
            return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    unpack_bundle(args.archive, args.destination)
    print("Validated and unpacked the three-file phone receipt bundle.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
