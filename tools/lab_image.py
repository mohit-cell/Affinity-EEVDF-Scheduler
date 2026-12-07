#!/usr/bin/env python3
"""Build a diskless test initramfs on the Ubuntu guest. No root access needed."""
import argparse
import gzip
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runner", type=Path, help="shell script to run inside the test VM")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name in ("bin", "dev", "sys", "proc", "tmp", "etc", "lab/build", "run"):
            (root / name).mkdir(parents=True, exist_ok=True)
        shutil.copy2(shutil.which("busybox"), root / "bin/busybox")
        for applet in ("sh", "mount", "poweroff", "cat", "uname", "mkdir", "sleep", "base64", "gzip"):
            (root / "bin" / applet).symlink_to("busybox")
        python = Path(sys.executable).resolve()
        stdlib = Path(sysconfig.get_path("stdlib"))
        dest = root / stdlib.relative_to("/")
        shutil.copytree(stdlib, dest, ignore=shutil.ignore_patterns("__pycache__", "test", "site-packages"))
        (root / "usr/bin").mkdir(parents=True, exist_ok=True)
        shutil.copy2(python, root / "usr/bin/python3")
        scheduler = repo / "build/affinity_eevdf"
        shutil.copy2(scheduler, root / "lab/build")
        shutil.copy2(repo / "build/worker", root / "lab/build")
        if (repo / "bench").is_dir():
            shutil.copytree(repo / "bench", root / "lab/bench", ignore=shutil.ignore_patterns("__pycache__"))
        if (repo / "build/test_policy").is_file():
            shutil.copy2(repo / "build/test_policy", root / "lab/build")
        # ldd reports the target loader as well as each transitive shared library.
        deps = subprocess.run(["ldd", python, scheduler, *stdlib.glob("lib-dynload/*.so")],
                              check=True, text=True, stdout=subprocess.PIPE).stdout
        for lib in set(re.findall(r"(/[^\s:]+)\s+\(0x", deps)):
            target = root / lib.lstrip("/")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(lib, target)
        shutil.copy2(args.runner, root / "lab/run.sh")
        init = root / "init"
        init.write_text("""#!/bin/sh
export PATH=/bin:/usr/bin PYTHONDONTWRITEBYTECODE=1
mount -t devtmpfs devtmpfs /dev
exec </dev/console >/dev/console 2>&1
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t tracefs tracefs /sys/kernel/tracing
cd /lab
sh /lab/run.sh
status=$?
echo "LAB_EXIT=$status"
poweroff -f
""")
        init.chmod(0o755)
        files = [".", *(str(p.relative_to(root)) for p in sorted(root.rglob("*")))]
        # cpio emits one archive with root ownership even when built as an ordinary user.
        with tempfile.TemporaryFile() as raw:
            subprocess.run(["cpio", "--quiet", "-o", "-H", "newc", "--owner=0:0", "--null"],
                           cwd=root, input=("\0".join(files) + "\0").encode(), stdout=raw, check=True)
            raw.seek(0)
            with gzip.open(args.output, "wb", compresslevel=1) as out:
                shutil.copyfileobj(raw, out)


if __name__ == "__main__":
    main()
