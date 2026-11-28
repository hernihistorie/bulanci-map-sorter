"""Write maps_files.json: the size and hashes of every map file in _MAPS_.

The map files themselves aren't in git (they are on coruscant, see
deploy_maps.py), so maps_files.json is what the website uses to describe them.

    uv run python maps_files.py                  # regenerate maps_files.json from _MAPS_
    uv run python maps_files.py --check DIR      # check DIR against maps_files.json
    uv run python maps_files.py --check DIR --sizes-only
"""

import argparse
import hashlib
import json
import sys
import zlib
from pathlib import Path

import blake3

MAPS_DIR = Path("_MAPS_")
OUTPUT = Path("maps_files.json")
HASHES = ("crc32", "md5", "sha1", "sha256", "blake3")


def file_info(path: Path) -> dict:
    """Size and hashes of `path`, all computed in one read."""
    crc = 0
    hashers = {
        "md5": hashlib.md5(),
        "sha1": hashlib.sha1(),
        "sha256": hashlib.sha256(),
        "blake3": blake3.blake3(),
    }
    size = 0
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            size += len(chunk)
            crc = zlib.crc32(chunk, crc)
            for h in hashers.values():
                h.update(chunk)
    return {"size": size, "crc32": f"{crc:08x}"} | {name: h.hexdigest() for name, h in hashers.items()}


def map_files(directory: Path) -> list[Path]:
    return sorted(p for p in directory.iterdir() if p.suffix == ".eap" and p.is_file())


def generate(maps_dir: Path, output: Path) -> None:
    files = {p.name: file_info(p) for p in map_files(maps_dir)}
    metadata = {p.stem for p in Path("maps_metadata").glob("*.json")}
    for name in sorted(metadata - {Path(n).stem for n in files}):
        print(f"warning: maps_metadata/{name}.json has no map file", file=sys.stderr)
    for name in sorted({Path(n).stem for n in files} - metadata):
        print(f"warning: {name}.eap has no maps_metadata/{name}.json", file=sys.stderr)
    with open(output, "w", encoding="utf-8") as f:
        json.dump(files, f, ensure_ascii=False, indent=4, sort_keys=True)
        f.write("\n")
    total = sum(info["size"] for info in files.values())
    print(f"{output}: {len(files)} maps, {total / 1e9:.2f} GB")


def check(directory: Path, expected_file: Path, sizes_only: bool) -> bool:
    """Check that `directory` holds exactly the files in `expected_file`, unchanged."""
    expected = json.loads(expected_file.read_text(encoding="utf-8"))
    present = {p.name: p for p in map_files(directory)}
    ok = True
    for name in sorted(expected.keys() - present.keys()):
        print(f"missing: {name}")
        ok = False
    for name in sorted(present.keys() - expected.keys()):
        print(f"not in {expected_file}: {name}")
        ok = False
    for name in sorted(expected.keys() & present.keys()):
        want = expected[name]
        if sizes_only:
            size = present[name].stat().st_size
            if size != want["size"]:
                print(f"differs: {name}: size {size}, expected {want['size']}")
                ok = False
            continue
        got = file_info(present[name])
        wrong = [key for key in ("size", *HASHES) if got[key] != want[key]]
        if wrong:
            print(f"differs: {name}: {', '.join(wrong)}")
            ok = False
    print(f"{directory}: {'OK' if ok else 'does not match'} ({len(expected)} maps in {expected_file})")
    return ok


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--maps", type=Path, default=MAPS_DIR, help="directory with the .eap files (default: _MAPS_)")
    parser.add_argument("--output", type=Path, default=OUTPUT, help="the JSON file (default: maps_files.json)")
    parser.add_argument("--check", type=Path, metavar="DIR", help="check DIR against the JSON file instead of writing it")
    parser.add_argument("--sizes-only", action="store_true", help="with --check, compare only names and sizes")
    args = parser.parse_args()
    if args.check:
        sys.exit(0 if check(args.check, args.output, args.sizes_only) else 1)
    generate(args.maps, args.output)


if __name__ == "__main__":
    main()
