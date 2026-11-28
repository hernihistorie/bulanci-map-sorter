"""Upload the map files in _MAPS_ to coruscant, where the website serves them from.

    uv run python deploy_maps.py            # upload, then verify
    uv run python deploy_maps.py --dry-run  # show what would be uploaded
    uv run python deploy_maps.py --checksum # also compare contents, not only sizes and times

Run maps_files.py first: the maps are uploaded only if _MAPS_ matches
maps_files.json, and the copy on coruscant is then checked against it.

The files go over SSH as the current user to a staging directory in their home
on the NAS (kept, so the next upload sends only what changed), and then `sudo`
copies them to TARGET, owned by OWNER and read-only for everyone else, and checks
their SHA-256. sudo may ask for your password. Needs rsync and sha256sum on both
ends.
"""

import argparse
import json
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from maps_files import MAPS_DIR, OUTPUT, check

TARGET = "/mnt/coruscant/homes/haweb/bulanci-maps"
OWNER = "haweb:haweb"
STAGING = "bulanci-maps-upload"  # relative to the home directory on the NAS


def run(cmd: list[str]) -> None:
    print("+", shlex.join(cmd), flush=True)
    subprocess.run(cmd, check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="list what would be uploaded, upload nothing")
    parser.add_argument("--checksum", action="store_true",
                        help="find changed files by their contents (slower; use when the check fails)")
    parser.add_argument("--host", help="SSH host")
    parser.add_argument("--port", type=int, help="SSH port (default: from ~/.ssh/config, else 22)")
    args = parser.parse_args()

    if not check(MAPS_DIR, OUTPUT, sizes_only=True):
        sys.exit(f"{MAPS_DIR} doesn't match {OUTPUT}; run `uv run python maps_files.py` first")
    files = json.loads(OUTPUT.read_text(encoding="utf-8"))

    with tempfile.TemporaryDirectory() as tmp:
        # One SSH connection for all the steps, so a key passphrase is asked for once
        control = ["-o", "ControlMaster=auto", "-o", f"ControlPath={tmp}/ssh-%C", "-o", "ControlPersist=120"]
        ssh = ["ssh", *control]
        if args.port is not None:
            ssh += ["-p", str(args.port)]
        rsync = ["rsync", "-e", shlex.join(ssh), "-rt", "--delete", "--partial", "--info=progress2"]
        if args.dry_run:
            rsync.append("--dry-run")
        if args.checksum:
            rsync.append("--checksum")

        sums = Path(tmp, "SHA256SUMS")
        sums.write_text("".join(f"{info['sha256']}  {name}\n" for name, info in sorted(files.items())), encoding="utf-8")

        try:
            run([*ssh, args.host, f"mkdir -p {STAGING}"])
            run([*rsync, str(sums), f"{args.host}:{STAGING}/SHA256SUMS"])
            run([*rsync, f"{MAPS_DIR}/", f"{args.host}:{STAGING}/maps/"])

            target = shlex.quote(TARGET)
            install = " && ".join([
                "exec <SHA256SUMS",
                f"mkdir -p {target}",
                f"rsync -a --delete{' --checksum' if args.checksum else ''} --chown={shlex.quote(OWNER)} --chmod=D755,F644 maps/ {target}/",
                f"cd {target}",
                "sha256sum --quiet --check -",
                f"echo {shlex.quote(f'{len(files)} maps in {TARGET}: OK')}",
            ])
            remote = f"cd {STAGING} && sudo sh -c {shlex.quote(install)}"
            if args.dry_run:
                print(f"would run on {args.host}: {remote}")
            else:
                run([*ssh, "-t", args.host, remote])
        except subprocess.CalledProcessError as e:
            sys.exit(f"failed (exit code {e.returncode}); if the SHA-256 check failed, try again with --checksum")
        finally:
            subprocess.run([*ssh, "-O", "exit", args.host], stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
