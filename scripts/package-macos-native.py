#!/usr/bin/env python3
"""Build a self-contained, Docker-free macOS native standalone package (.app, .dmg, .tar.gz).

Starts from a clean public source package (scripts/package-standalone.py allowlist),
prebuilds frontend + production node_modules, bundles Node >=22.13 and relocatable
PostgreSQL 16 (with verified Mach-O dylib relocation and ad-hoc codesign), and
wraps everything in GroupDesk.app + .dmg + .tar.gz with SHA256SUMS.
"""
import argparse
import datetime
import hashlib
import json
import os
import platform
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import zlib
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PG_TOOLS = [
    "postgres",
    "initdb",
    "pg_ctl",
    "psql",
    "pg_isready",
    "createdb",
    "pg_dump",
    "pg_dumpall",
    "pg_restore",
    "pg_config",
]


def fail(msg):
    raise RuntimeError(msg)


def run(args, **kw):
    return subprocess.run([str(a) for a in args], check=True, **kw)


def capture(args, **kw):
    return subprocess.check_output([str(a) for a in args], text=True, **kw).strip()


def sha256_file(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_node_version(text):
    m = re.match(r"v?(\d+)\.(\d+)\.(\d+)", text.strip())
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def detect_node(explicit=None):
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    which_node = shutil.which("node")
    if which_node:
        candidates.append(Path(which_node))
    nvm_dir = Path.home() / ".nvm/versions/node"
    if nvm_dir.is_dir():
        for entry in sorted(nvm_dir.iterdir(), reverse=True):
            candidates.append(entry / "bin/node")
    for p in [Path("/opt/homebrew/opt/node@22/bin/node"), Path("/opt/homebrew/bin/node"), Path("/usr/local/bin/node")]:
        candidates.append(p)
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            try:
                ver = capture([cand, "-v"])
                if parse_node_version(ver) >= (22, 13, 0):
                    real = cand.resolve()
                    npm = real.parent / "npm"
                    if npm.is_file():
                        return real, npm, ver
            except (subprocess.CalledProcessError, OSError):
                continue
    fail("Could not find Node.js >= 22.13 with npm on this Mac.")


def detect_postgres(explicit=None):
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    candidates.extend([
        Path("/opt/homebrew/opt/postgresql@16"),
        Path("/usr/local/opt/postgresql@16"),
    ])
    which_pg = shutil.which("postgres")
    if which_pg:
        candidates.append(Path(which_pg).resolve().parent.parent)
    for prefix in candidates:
        bin_dir = prefix / "bin"
        if bin_dir.is_dir() and all((bin_dir / t).is_file() for t in PG_TOOLS):
            ver = capture([bin_dir / "postgres", "--version"])
            return prefix.resolve(), ver
    fail("Could not find PostgreSQL 16 installation (e.g. /opt/homebrew/opt/postgresql@16).")


def is_macho(path):
    if not path.is_file() or path.is_symlink():
        return False
    try:
        with path.open("rb") as f:
            magic = f.read(4)
        return magic in {
            b"\xcf\xfa\xed\xfe",  # MH_MAGIC_64
            b"\xfe\xed\xfa\xcf",  # MH_CIGAM_64
            b"\xca\xfe\xba\xbe",  # FAT_MAGIC
            b"\xbe\xba\xfe\xca",  # FAT_CIGAM
        }
    except OSError:
        return False


def otool_deps(path):
    out = capture(["otool", "-L", str(path)])
    deps = []
    for line in out.splitlines()[1:]:
        line = line.strip()
        if not line:
            continue
        dep = line.split(" (", 1)[0].strip()
        if dep:
            deps.append(dep)
    return deps


def otool_rpaths(path):
    out = capture(["otool", "-l", str(path)])
    rpaths = []
    lines = out.splitlines()
    for idx, line in enumerate(lines):
        if "cmd LC_RPATH" in line:
            for sub in lines[idx + 1 : idx + 6]:
                m = re.search(r"path\s+(.+?)\s+\(offset", sub)
                if m:
                    rpaths.append(m.group(1).strip())
                    break
    return rpaths


def is_system_dep(dep):
    return dep.startswith("/usr/lib/") or dep.startswith("/System/Library/")


def resolve_dep_source(dep, orig_file, pg_prefix):
    orig_dir = orig_file.parent
    if dep.startswith("/"):
        p = Path(dep)
        if p.exists():
            return p.resolve()
    elif dep.startswith("@loader_path/"):
        rel = dep[len("@loader_path/"):]
        p = (orig_dir / rel).resolve()
        if p.exists():
            return p
    elif dep.startswith("@executable_path/"):
        rel = dep[len("@executable_path/"):]
        p = (pg_prefix / "bin" / rel).resolve()
        if p.exists():
            return p
    elif dep.startswith("@rpath/"):
        rel = dep[len("@rpath/"):]
        search_dirs = []
        for rp in otool_rpaths(orig_file):
            if rp.startswith("@loader_path"):
                search_dirs.append((orig_dir / rp[len("@loader_path"):].lstrip("/")).resolve())
            elif rp.startswith("@executable_path"):
                search_dirs.append((pg_prefix / "bin" / rp[len("@executable_path"):].lstrip("/")).resolve())
            else:
                search_dirs.append(Path(rp))
        search_dirs.extend([orig_dir, pg_prefix / "lib"])
        for d in search_dirs:
            cand = (d / rel).resolve()
            if cand.exists():
                return cand
    fail(f"Could not resolve Mach-O dependency {dep} referenced by {orig_file}")


def bundle_relocatable_postgres(pg_prefix, dest_pg):
    """Copy PostgreSQL 16 binaries, extensions, share data, and transitive Homebrew dylibs,
    rewriting Mach-O load commands to @loader_path and ad-hoc signing every binary."""
    bin_dir = dest_pg / "bin"
    lib_dir = dest_pg / "lib"
    pkglib_dir = lib_dir / "postgresql"
    share_dir = dest_pg / "share/postgresql@16"
    bin_dir.mkdir(parents=True, exist_ok=True)
    pkglib_dir.mkdir(parents=True, exist_ok=True)

    # Track (bundled_path -> original_source_path) for dependency resolution.
    origin_map = {}
    queue = deque()

    for tool in PG_TOOLS:
        src = (pg_prefix / "bin" / tool).resolve()
        dst = bin_dir / tool
        shutil.copy2(src, dst)
        dst.chmod(0o755)
        origin_map[dst] = src
        queue.append(dst)

    # Copy libpq and core PostgreSQL dylibs (skip static .a archives).
    for item in (pg_prefix / "lib").iterdir():
        if item.is_file() and item.suffix == ".dylib" and not item.is_symlink():
            dst = lib_dir / item.name
            shutil.copy2(item.resolve(), dst)
            dst.chmod(0o755)
            origin_map[dst] = item.resolve()
            queue.append(dst)

    # Copy PostgreSQL server loadable modules (.so / .dylib).
    src_pkglib = pg_prefix / "lib/postgresql"
    if src_pkglib.is_dir():
        for item in src_pkglib.iterdir():
            if item.is_file() and item.suffix in {".so", ".dylib"} and not item.is_symlink():
                dst = pkglib_dir / item.name
                shutil.copy2(item.resolve(), dst)
                dst.chmod(0o755)
                origin_map[dst] = item.resolve()
                queue.append(dst)

    # Copy share data required by initdb and runtime (timezone, encodings, tsearch, postgres.bki).
    src_share = pg_prefix / "share/postgresql@16"
    if not src_share.is_dir():
        src_share = pg_prefix / "share/postgresql"
    if not src_share.is_dir():
        fail(f"PostgreSQL share directory not found under {pg_prefix}/share")
    shutil.copytree(
        src_share,
        share_dir,
        symlinks=False,
        ignore=shutil.ignore_patterns("man", "doc"),
    )

    processed = set()
    bundled_dylibs = {}  # basename -> bundled Path

    while queue:
        target = queue.popleft()
        if target in processed or not is_macho(target):
            continue
        processed.add(target)
        orig_src = origin_map[target]
        in_lib_root = target.parent == lib_dir

        if target.suffix == ".dylib":
            run(["install_name_tool", "-id", f"@loader_path/{target.name}", str(target)])

        for dep in otool_deps(target):
            if is_system_dep(dep):
                continue
            dep_name = Path(dep).name
            # Skip self-install-name entry in dylibs.
            if target.suffix == ".dylib" and dep_name == target.name:
                continue
            if dep_name not in bundled_dylibs:
                resolved = resolve_dep_source(dep, orig_src, pg_prefix)
                dst_lib = lib_dir / dep_name
                if not dst_lib.exists():
                    shutil.copy2(resolved, dst_lib)
                    dst_lib.chmod(0o755)
                    origin_map[dst_lib] = resolved
                    queue.append(dst_lib)
                bundled_dylibs[dep_name] = dst_lib
            new_ref = f"@loader_path/{dep_name}" if in_lib_root else f"@loader_path/../lib/{dep_name}"
            if dep != new_ref:
                run(["install_name_tool", "-change", dep, new_ref, str(target)])

    # Verification pass: ensure ZERO non-system external dylib references remain.
    macho_files = [p for p in sorted(dest_pg.rglob("*")) if is_macho(p)]
    external_refs = []
    for mf in macho_files:
        for dep in otool_deps(mf):
            if is_system_dep(dep) or dep.startswith("@loader_path/"):
                continue
            external_refs.append((str(mf.relative_to(dest_pg)), dep))
    if external_refs:
        fail(f"Unrelocated Mach-O dependencies found: {external_refs[:5]}")

    # Ad-hoc sign all Mach-O files (required on Apple Silicon after install_name_tool).
    order = (
        [p for p in macho_files if p.parent == lib_dir]
        + [p for p in macho_files if p.parent == pkglib_dir]
        + [p for p in macho_files if p.parent == bin_dir]
    )
    for mf in order:
        run(["codesign", "--force", "--sign", "-", str(mf)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    license_root = dest_pg / "dependency-licenses"
    seen = set()
    for original in origin_map.values():
        parts = original.parts
        if "Cellar" not in parts:
            continue
        index = parts.index("Cellar")
        if len(parts) < index + 3:
            continue
        prefix = Path(*parts[:index+3])
        if prefix in seen:
            continue
        seen.add(prefix)
        for path in prefix.rglob("*"):
            if path.is_file() and path.name.upper().startswith(("LICENSE", "COPYING", "COPYRIGHT", "NOTICE")):
                dest = license_root / prefix.parent.name / str(path.relative_to(prefix))
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, dest)
    return len(macho_files)


def render_icon_png(size):
    raw = bytearray()
    cx, cy = size / 2.0, size / 2.0
    scale = size / 512.0
    pad = 36.0 * scale
    corner = 88.0 * scale
    half_box = size / 2.0 - pad - corner
    for y in range(size):
        raw.append(0)
        for x in range(size):
            rx = max(0.0, abs(x - cx) - half_box)
            ry = max(0.0, abs(y - cy) - half_box)
            if (rx * rx + ry * ry) ** 0.5 > corner:
                raw.extend((0, 0, 0, 0))
                continue
            t = (x + y) / (2.0 * size)
            r = int(38 + (24 * t))
            g = int(78 + (58 * t))
            b = int(214 - (20 * t))
            dx, dy = (x - cx) / scale, (y - cy) / scale
            rad = (dx * dx + dy * dy) ** 0.5
            in_ring = 92.0 <= rad <= 140.0 and not (dx > 18.0 and -65.0 < dy < -8.0)
            in_bar = (12.0 <= dx <= 140.0) and (-12.0 <= dy <= 34.0)
            if in_ring or in_bar:
                r, g, b = 255, 255, 255
            raw.extend((r, g, b, 255))

    def png_chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", ihdr) + png_chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + png_chunk(b"IEND", b"")


def generate_app_icon_icns(dest_icns):
    """Generate a valid macOS .icns app icon with PNG-encoded ic07/ic08/ic09 chunks."""
    chunks = bytearray()
    for tag, px in [(b"ic07", 128), (b"ic08", 256), (b"ic09", 512)]:
        png_bytes = render_icon_png(px)
        chunks.extend(tag + struct.pack(">I", 8 + len(png_bytes)) + png_bytes)
    dest_icns.write_bytes(b"icns" + struct.pack(">I", 8 + len(chunks)) + bytes(chunks))


LAUNCHER_SCRIPT = r'''#!/bin/bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
BUNDLE_DIR="$APP_DIR/Resources/bundle"
MANAGE="$BUNDLE_DIR/distribution/manage-macos.py"
CLEANUP="$BUNDLE_DIR/distribution/macos-cleanup.py"
SETUP="$BUNDLE_DIR/distribution/macos-setup.py"
TARGET="$HOME/Library/Application Support/GroupDesk/default"


run_in_terminal() {
  osascript - "$1" <<'APPLESCRIPT'
on run argv
  tell application "Terminal"
    activate
    do script (item 1 of argv)
  end tell
end run
APPLESCRIPT
}

show_alert() {
  osascript - "$1" "$2" <<'APPLESCRIPT'
on run argv
  display alert (item 1 of argv) message (item 2 of argv) as critical
end run
APPLESCRIPT
}

PY="$BUNDLE_DIR/runtime/python/bin/python3"
if [[ ! -x "$PY" ]]; then
  show_alert "App文件不完整" "请重新复制完整的GroupDesk App。此版本自带运行组件，不需要另外安装Python或Homebrew。"
  exit 1
fi
export PATH="$BUNDLE_DIR/runtime/python/bin:$BUNDLE_DIR/runtime/node/bin:$BUNDLE_DIR/runtime/gnupg/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=""
export SSL_CERT_FILE="$BUNDLE_DIR/runtime/python/ssl/cert.pem"


CHOICE="$(osascript - <<'APPLESCRIPT' 2>/dev/null || true
set answer to choose from list {"启动或打开 GroupDesk", "停止 GroupDesk", "查看运行记录", "卸载与清理"} with title "GroupDesk · 本机控制台" with prompt "启动使用，或选择“卸载与清理”查看处理范围。现在不会删除资料。" OK button name "继续" cancel button name "关闭" default items {"启动或打开 GroupDesk"}
if answer is false then return ""
return item 1 of answer
APPLESCRIPT
)"
case "$CHOICE" in
  "卸载与清理")
    exec "$PY" -I -B "$CLEANUP" gui --target "$TARGET" --app "$APP_DIR/.."
    ;;
  "停止 GroupDesk")
    if [[ -f "$TARGET/instance.json" ]]; then
      "$PY" -I -B "$MANAGE" down --target "$TARGET"
    fi
    osascript -e 'display dialog "GroupDesk 已停止。资料仍保留；需要时可再次打开 App。" with title "GroupDesk" buttons {"关闭"}'
    exit 0
    ;;
  "查看运行记录")
    if [[ -f "$TARGET/instance.json" ]]; then
      printf -v LOG_CMD '%q ' "$PY" "$MANAGE" logs --target "$TARGET" --lines 100
      run_in_terminal "$LOG_CMD"
    else
      show_alert "还没有运行记录" "这份 GroupDesk 尚未完成首次设置。"
    fi
    exit 0
    ;;
  "启动或打开 GroupDesk") ;;
  *) exit 0 ;;
esac

exec "$PY" -I -B "$SETUP" gui --target "$TARGET"

'''


def verify_source_bundle(root):
    sums = root / "SHA256SUMS"
    if not sums.is_file():
        fail("Source package missing SHA256SUMS")
    for line in sums.read_text().splitlines():
        if not line.strip():
            continue
        expected, rel = line.split("  ", 1)
        target = root / rel
        if not target.is_file() or sha256_file(target) != expected:
            fail(f"Source bundle checksum mismatch: {rel}")


def bundle_python(archive, expected_sha, destination):
    if sha256_file(archive) != expected_sha:
        fail("Python runtime checksum mismatch")
    with tempfile.TemporaryDirectory(prefix="gd-python-unpack-") as temp:
        unpack = Path(temp)
        with tarfile.open(archive) as tar:
            tar.extractall(unpack, filter="data")
        roots = list(unpack.iterdir())
        if len(roots) != 1 or roots[0].name != "python":
            fail("Unexpected standalone Python layout")
        shutil.copytree(roots[0], destination, symlinks=True)
    if not (destination / "bin/python3").is_file():
        fail("Standalone Python executable missing")
    for path in destination.rglob("*"):
        if path.is_symlink() and not path.resolve().is_relative_to(destination.resolve()):
            fail("Python runtime link escapes bundle")
        if is_macho(path):
            for dep in otool_deps(path):
                if is_system_dep(dep) or dep == path.name:
                    continue
                if dep.startswith("/"):
                    fail("External Python runtime dependency: " + dep)
                target = resolve_dep_source(dep, path, destination)
                if not target.is_relative_to(destination.resolve()):
                    fail("Python dependency escapes runtime")
            run(["codesign", "--force", "--sign", "-", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    certs = list(destination.glob("lib/python*/site-packages/pip/_vendor/certifi/cacert.pem"))
    if certs:
        (destination / "ssl").mkdir(exist_ok=True)
        shutil.copy2(certs[0], destination / "ssl/cert.pem")
    env = {**os.environ, "PYTHONHOME": str(destination), "PYTHONNOUSERSITE": "1", "PYTHONPATH": ""}
    return capture([destination / "bin/python3", "-I", "-B", "-c", "import ssl,sqlite3,ctypes,json;import sys;print(sys.version.split()[0])"], env=env)


def bundle_gnupg(source, destination, lock):
    manifest = json.loads((source / "BUILD-MANIFEST.json").read_text())
    expected = next(item["version"] for item in lock["gnupg"] if item["name"] == "gnupg")
    if manifest["version"] != expected or not manifest["corresponding_source_included"]:
        fail("GnuPG build provenance mismatch")
    for item in lock["gnupg"]:
        if sha256_file(source / "corresponding-source" / item["file"]) != item["sha256"]:
            fail("GnuPG corresponding source checksum mismatch")
    shutil.copytree(source, destination, symlinks=False)
    for name in ("gpg", "gpg-agent", "gpgconf"):
        path = destination / "bin" / name
        if not path.is_file() or any(not is_system_dep(dep) for dep in otool_deps(path)):
            fail("GnuPG runtime is missing or has external dependencies")
        run(["codesign", "--force", "--sign", "-", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return capture([destination / "bin/gpg", "--version"]).splitlines()[0]


def replace_portable_pg_libraries(source, postgres, lock):
    report = json.loads((source / "BUILD-MANIFEST.json").read_text())
    if report["source"] != lock["postgres_portable_dependencies"] or report["minimum_macos"] != lock["minimum_macos"]:
        fail("Portable PostgreSQL dependency provenance mismatch")
    for name, expected in report["files"].items():
        if sha256_file(source / name) != expected:
            fail("Portable dependency checksum mismatch")
    names = {"libssl.3.dylib", "libcrypto.3.dylib", "libzstd.1.dylib"}
    for name in names:
        dest = postgres / "lib" / name
        shutil.copy2(source / "lib" / name, dest)
        dest.chmod(0o755)
        for dep in otool_deps(dest):
            if is_system_dep(dep):
                continue
            target = Path(dep).name
            if target not in names:
                fail("Unexpected portable dependency: " + dep)
            run(["install_name_tool", "-change", dep, "@loader_path/" + target, str(dest)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        run(["install_name_tool", "-id", "@loader_path/" + name, str(dest)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        run(["codesign", "--force", "--sign", "-", str(dest)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    shutil.copytree(source / "licenses", postgres / "portable-dependency-licenses")
    (postgres / "PORTABLE-DEPENDENCIES.json").write_text(json.dumps(report, indent=2) + "\n")


def bundle_distribution_sources(archive_folder, bundle, lock, pg_prefix):
    target = bundle / "runtime/corresponding-source"
    target.mkdir(parents=True)
    for item in [*lock["redistribution_sources"], *lock["postgres_portable_dependencies"]]:
        source = archive_folder / ("redistribution-source/" + item["file"] if item in lock["redistribution_sources"] else item["file"])
        if sha256_file(source) != item["sha256"]:
            fail("Redistributed source checksum mismatch")
        shutil.copy2(source, target / item["file"])
    for recipe in (archive_folder / "redistribution-source").glob("*.rb"):
        shutil.copy2(recipe, target / recipe.name)
    (target / "POSTGRES-CONFIGURE.txt").write_text(capture([pg_prefix / "bin/pg_config", "--configure"]) + "\n")
    recipes = bundle / "runtime/build-recipes"
    recipes.mkdir()
    for name in ("package-macos-native.py", "build-macos-gnupg.py", "build-macos-portable-libs.py"):
        source = Path(__file__).parent / name
        if not source.exists():
            fail("Runtime build recipe missing")
        shutil.copy2(source, recipes / name)
    (target / "README.txt").write_text("Corresponding sources, patches and original build recipes for bundled command-line components are included here. GnuPG has its own complete source folder under runtime/gnupg/corresponding-source. Versions and source checksums are in runtime/RUNTIME-LOCK.json; relocation/signing recipes are in runtime/build-recipes.\n")


def verify_runtime_minimum(bundle, minimum):
    limit = tuple(int(p) for p in minimum.split("."))
    for path in (bundle / "runtime").rglob("*"):
        if not is_macho(path):
            continue
        data = capture(["otool", "-l", str(path)])
        matches = re.findall(r"\bminos\s+([0-9.]+)", data)
        matches += re.findall(r"cmd LC_VERSION_MIN_MACOSX\s+cmdsize \d+\s+version ([0-9.]+)", data)
        for value in matches:
            parts = tuple(int(p) for p in value.split("."))
            if (parts + (0,0,0))[:3] > (limit + (0,0,0))[:3]:
                fail(f"Runtime {path.name} requires macOS {value}, above declared {minimum}")


def main():
    if sys.platform != "darwin":
        fail("scripts/package-macos-native.py must be run on macOS")

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--version", required=True, help="Package version tag, e.g. 0.1.0-standalone-macos-rc1")
    p.add_argument("--name-prefix", default="groupdesk-standalone", help="Output filename prefix")
    p.add_argument("--output-dir", required=True, help="Directory where .dmg, .tar.gz, and receipts are written")
    p.add_argument("--source-tar", help="Existing clean source .tar.gz from scripts/package-standalone.py")
    p.add_argument("--node-bin", help="Path to Node.js >=22.13 binary")
    p.add_argument("--postgres-prefix", help="Path to PostgreSQL 16 prefix (e.g. /opt/homebrew/opt/postgresql@16)")
    p.add_argument("--stage-dir", help="Optional persistent directory to export dmg-stage (GroupDesk.app)")
    p.add_argument("--python-runtime", help="Pinned standalone Python install_only archive")
    p.add_argument("--gnupg-runtime", help="Private GnuPG build output with corresponding source")
    p.add_argument("--portable-pg-libs", help="Checked macOS-targeted OpenSSL/Zstd build")
    p.add_argument("--base-runtime-app", help="Previously verified self-contained App; reuse public runtime only")
    p.add_argument("--robot-runtime", required=True, help="Complete offline Mac robot runtime")
    p.add_argument("--runtime-lock", required=True, help="Reviewed runtime versions and SHA256 lock")
    p.add_argument("--dmg-only", action="store_true", help="Produce only the graphical Mac DMG")
    p.add_argument("--skip-dmg", action="store_true", help="Skip hdiutil .dmg creation (e.g. to sign/notarize app first)")
    a = p.parse_args()
    if a.dmg_only and a.skip_dmg:
        fail("Cannot skip both distribution formats")
    lock = json.loads(Path(a.runtime_lock).read_text())
    if lock["platform"] != "darwin/" + platform.machine():
        fail("Runtime lock architecture does not match build host")

    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", a.version):
        fail("Invalid version string")

    arch = platform.machine()
    node_bin, npm_bin, node_ver = detect_node(a.node_bin)
    pg_prefix, pg_ver = detect_postgres(a.postgres_prefix)

    out_dir = Path(a.output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    bundle_name = f"{a.name_prefix}-macos-{arch}"
    tar_dest = out_dir / f"{bundle_name}.tar.gz"
    dmg_dest = out_dir / f"{bundle_name}.dmg"
    if tar_dest.exists() or dmg_dest.exists():
        fail("Output package files already exist; choose a new output directory or name prefix")

    with tempfile.TemporaryDirectory(prefix="gd-macos-build-") as tmp:
        tmp = Path(tmp)
        if a.source_tar:
            source_tar = Path(a.source_tar).resolve()
        else:
            source_tar = tmp / f"source-{a.version}.tar.gz"
            run([sys.executable, str(ROOT / "scripts/package-standalone.py"), "--output", str(source_tar), "--version", a.version])
        source_sha = sha256_file(source_tar)

        unpack = tmp / "unpack"
        unpack.mkdir()
        with tarfile.open(source_tar, "r:gz") as tar:
            for m in tar:
                rel = Path(m.name)
                if rel.is_absolute() or ".." in rel.parts or m.issym() or m.islnk():
                    fail(f"Unsafe source tarball member: {m.name}")
            tar.extractall(unpack)
        roots = [d for d in unpack.iterdir() if d.is_dir()]
        if len(roots) != 1:
            fail("Expected a single root directory in source tarball")
        bundle = roots[0]
        verify_source_bundle(bundle)

        # Build frontend and prune to production dependencies using Node >=22.13.
        build_env = os.environ.copy()
        build_env["PATH"] = f"{node_bin.parent}:{build_env.get('PATH', '/usr/bin:/bin')}"
        run([npm_bin, "ci", "--no-fund"], cwd=str(bundle), env=build_env)
        run([npm_bin, "run", "build"], cwd=str(bundle), env=build_env)
        shutil.rmtree(bundle / "node_modules")
        run([npm_bin, "ci", "--omit=dev", "--no-fund"], cwd=str(bundle), env=build_env)
        if not (bundle / "dist/index.html").is_file():
            fail("Frontend build output dist/index.html missing")

        if a.base_runtime_app:
            base = Path(a.base_runtime_app).resolve() / "Contents/Resources/bundle"
            prior = json.loads((base / "RUNTIME-MANIFEST.json").read_text())
            if not prior.get("offline_self_contained") or prior.get("private_data_included") is not False or prior["platform"] != "darwin/" + arch:
                fail("A verified clean self-contained runtime App is required")
            run(["codesign", "--verify", "--deep", "--strict", str(Path(a.base_runtime_app).resolve())])
            shutil.copytree(base / "runtime", bundle / "runtime", symlinks=True, ignore=lambda folder,names: {"robot"} if Path(folder)==base / "runtime" else set())
            node_ver, pg_ver = prior["node_version"], prior["postgres_version"]
            python_version, gnupg_version = prior["python_version"], prior["gnupg_version"]
            pg_macho_count = prior["postgres_relocated_macho_files"]
        else:
            # Bundle standalone Node binary and verify zero external non-system dylib dependencies.
            dest_node = bundle / "runtime/node/bin/node"
            dest_node.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(node_bin, dest_node)
            dest_node.chmod(0o755)
            node_ext = [d for d in otool_deps(dest_node) if not is_system_dep(d)]
            if node_ext:
                fail(f"Node binary has non-system dylib dependencies: {node_ext}")
            run(["codesign", "--force", "--sign", "-", str(dest_node)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            # Bundle relocatable PostgreSQL 16.
            pg_macho_count = bundle_relocatable_postgres(pg_prefix, bundle / "runtime/postgres")
            replace_portable_pg_libraries(Path(a.portable_pg_libs).resolve(), bundle / "runtime/postgres", lock)

            python_version = bundle_python(Path(a.python_runtime).resolve(), lock["python"]["sha256"], bundle / "runtime/python")
            gnupg_version = bundle_gnupg(Path(a.gnupg_runtime).resolve(), bundle / "runtime/gnupg", lock)
            verify_runtime_minimum(bundle, lock["minimum_macos"])
            bundle_distribution_sources(Path(a.python_runtime).resolve().parent, bundle, lock, pg_prefix)
            shutil.copy2(a.runtime_lock, bundle / "runtime/RUNTIME-LOCK.json")
            licenses = bundle / "runtime/licenses"
            licenses.mkdir(exist_ok=True)
            node_license = node_bin.parent.parent / "LICENSE"
            if not node_license.is_file():
                fail("Node runtime license missing")
            shutil.copy2(node_license, licenses / "NODE-LICENSE.txt")
            license_input = Path(a.python_runtime).resolve().parent / "licenses"
            for item in [*lock["python_licenses"], lock["postgres_license"]]:
                src = license_input / item["file"]
                if sha256_file(src) != item["sha256"]:
                    fail("Third-party license checksum mismatch")
                shutil.copy2(src, licenses / item["file"])
        robot_input = Path(a.robot_runtime).resolve()
        robot_manifest = json.loads((robot_input / "ROBOT-MANIFEST.json").read_text())
        if robot_manifest.get("native_account_guard_contract") != 1 or robot_manifest.get("platform") != "darwin/" + arch or robot_manifest.get("private_data_included") is not False or robot_manifest.get("runtime_download_required") is not False:
            fail("Complete clean robot runtime required")
        for line in (robot_input / "SHA256SUMS").read_text().splitlines():
            expected, relative = line.split(None, 1)
            if Path(relative).is_absolute() or ".." in Path(relative).parts or sha256_file(robot_input / relative) != expected:
                fail("Robot runtime checksum mismatch")
        shutil.copytree(robot_input, bundle / "runtime/robot")
        verify_runtime_minimum(bundle, lock["minimum_macos"])

        # Write runtime manifest & top-level SHA256SUMS.
        runtime_manifest = {
            "build_provenance": json.loads((bundle / "distribution/BUILD-PROVENANCE.json").read_text()) if (bundle / "distribution/BUILD-PROVENANCE.json").exists() else None,
            "format": 1,
            "version": a.version,
            "platform": f"darwin/{arch}",
            "macos_build_host": platform.mac_ver()[0],
            "docker_required": False,
            "offline_self_contained": True,
            "robot_components_included": True,
            "robot_runtime": robot_manifest,
            "python_version": python_version,
            "gnupg_version": gnupg_version,
            "runtime_lock": lock,
            "private_data_included": False,
            "private_images_used": False,
            "source_package_sha256": source_sha,
            "node_version": node_ver,
            "postgres_version": pg_ver,
            "postgres_relocated_macho_files": pg_macho_count,
            "relocation_verified": True,
            "created": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        (bundle / "RUNTIME-MANIFEST.json").write_text(json.dumps(runtime_manifest, ensure_ascii=False, indent=2) + "\n")

        # 1. Create CLI .tar.gz bundle.
        if not a.dmg_only:
            with tarfile.open(tar_dest, "w:gz") as tar:
                tar.add(bundle, arcname=bundle_name)

        # 2. Wrap into GroupDesk.app and optionally create .dmg.
        if a.stage_dir:
            dmg_stage = Path(a.stage_dir).resolve()
            if dmg_stage.exists():
                fail("Stage directory already exists")
            dmg_stage.mkdir(parents=True)
        else:
            dmg_stage = tmp / "dmg-stage"
            dmg_stage.mkdir()
        app_root = dmg_stage / "GroupDesk.app"
        contents = app_root / "Contents"
        macos_dir = contents / "MacOS"
        res_dir = contents / "Resources"
        macos_dir.mkdir(parents=True)
        res_dir.mkdir(parents=True)

        info_plist = {
            "CFBundleDevelopmentRegion": "zh_CN",
            "CFBundleDisplayName": "GroupDesk",
            "CFBundleExecutable": "GroupDesk",
            "CFBundleIconFile": "AppIcon",
            "CFBundleIdentifier": "com.groupdesk.standalone",
            "CFBundleInfoDictionaryVersion": "6.0",
            "CFBundleName": "GroupDesk",
            "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": "0.1.0",
            "CFBundleVersion": (lambda m: f"{int(m[1])%100*100+int(m[2])}.{int(m[3])}.{int(m[4])}" if m else "1")(re.search(r"(\d{4})(\d{2})(\d{2})-r(\d+)$", a.version)),
            "LSMinimumSystemVersion": lock["minimum_macos"],
            "NSHighResolutionCapable": True,
            "NSAppleEventsUsageDescription": "由你确认后打开微信并准备本机器人；不会替你登录。",
            "NSScreenCaptureUsageDescription": "仅在你授权的微信群核对窗口和发送结果，防止发错群或重复发送。",
        }
        with (contents / "Info.plist").open("wb") as f:
            plistlib.dump(info_plist, f)

        generate_app_icon_icns(res_dir / "AppIcon.icns")
        launcher = macos_dir / "GroupDesk"
        launcher.write_text(LAUNCHER_SCRIPT)
        launcher.chmod(0o755)
        shutil.copytree(bundle, res_dir / "bundle", symlinks=True)

        # Ad-hoc sign the outer .app bundle (inner Mach-O binaries are already signed individually).
        run(["codesign", "--force", "--sign", "-", str(app_root)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        os.symlink("/Applications", dmg_stage / "Applications")
        readme_src = bundle / "distribution/README-macos.md"
        if readme_src.is_file():
            shutil.copy2(readme_src, dmg_stage / "安装与使用说明.md")
        simple_guide = bundle / "distribution/INSTALL-macos.txt"
        if simple_guide.is_file():
            shutil.copy2(simple_guide, dmg_stage / "先看这里.txt")

        if not a.skip_dmg:
            run([
                "hdiutil",
                "create",
                "-volname",
                "GroupDesk",
                "-srcfolder",
                str(dmg_stage),
                "-ov",
                "-format",
                "UDZO",
                str(dmg_dest),
            ], stdout=subprocess.DEVNULL)

    artifacts = {}
    sums_lines = []
    if tar_dest.is_file():
        tar_sha = sha256_file(tar_dest)
        artifacts["tar_gz"] = {"file": tar_dest.name, "sha256": tar_sha, "bytes": tar_dest.stat().st_size}
        sums_lines.append(f"{tar_sha}  {tar_dest.name}")
    if not a.skip_dmg and dmg_dest.is_file():
        dmg_sha = sha256_file(dmg_dest)
        artifacts["dmg"] = {"file": dmg_dest.name, "sha256": dmg_sha, "bytes": dmg_dest.stat().st_size}
        sums_lines.append(f"{dmg_sha}  {dmg_dest.name}")
    (out_dir / "SHA256SUMS").write_text("\n".join(sums_lines) + "\n")

    result = {
        "build_provenance": runtime_manifest.get("build_provenance"),
        "version": a.version,
        "platform": f"darwin/{arch}",
        "docker_required": False,
        "private_data_included": False,
        "source_package_sha256": source_sha,
        "node_version": node_ver,
        "postgres_version": pg_ver,
        "python_version": python_version,
        "gnupg_version": gnupg_version,
        "offline_self_contained": True,
        "relocation_verified": True,
        "artifacts": artifacts,
    }
    (out_dir / "macos-package-result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
