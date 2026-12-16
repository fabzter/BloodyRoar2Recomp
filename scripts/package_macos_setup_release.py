"""Build the arm64 setup ZIP from a pinned, patched source checkout and its build."""

import argparse
import hashlib
import os
from pathlib import Path, PurePosixPath
import plistlib
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import zipfile


SCRIPTS = Path(__file__).resolve().parent
APP_NAME = "Bloody Roar II Setup"
CONTENTS = f"{APP_NAME}.app/Contents"
MACOS = f"{CONTENTS}/MacOS"
RESOURCES = f"{CONTENTS}/Resources"
EXE = "BloodyRoar2_Recompiled_USA"
APP_CONFIG = "game_us.toml"
HOST = f"{MACOS}/{EXE}"
SDK_BIN = "psxrecomp/recompiler/build"
EMITTERS = ("psxrecomp-game", "psxrecomp-bios")
NATIVE = {HOST, *(f"{SDK_BIN}/{name}" for name in EMITTERS)}
BIOS_SOURCE = "psxrecomp/bios/openbios.bin"
BIOS_APP = f"{MACOS}/bios/openbios.bin"
OPENBIOS_SHA = "fabe498fbf224e4721f12f31b6f5fe0659205e341dc4e5c5f91b9bd1a1011c57"
HOST_SOURCE = "psxrecomp/host/psxrecomp_codegen_host.c"
RUNTIME_SOURCE = "psxrecomp/runtime/src/main.cpp"
HID_SOURCE = "src/platform/psx_macos_hid_rumble.cpp"
SOURCE_STAMP_PREFIX = b"BR2_MACOS_SETUP_SOURCE_V1:"
SETUP_NOTICE = b"This executable is the first-run setup host (no game/BIOS code linked)."
DEPS = "psxrecomp/third_party/deps.manifest"
PROJECT = {
    "CMakeLists.txt", "LICENSE", "VERSION", "psx_symbols.h", "symbols.toml",
    "codegen_setup.c", "codegen_setup.h", "codegen_setup_us.c", "codegen_setup_japan.c",
    "game.toml", "game_us.toml", "game_japan.toml", "game_options.toml",
    "framework_pins.txt", "catalog_identity.json", "catalog_identity_us.json",
    "catalog_identity_japan.json", "disc_probe.json", "disc_probe_us.json",
    "assets/psxrecomp.ico", "assets/psxrecomp.png",
}
TOOLS = {f"psxrecomp/tools/{tool}" for tool in (
    "sdk_progress.py", "disc_companion.py", "toolchain_pack.py", "prepare_disc.py",
    "bios_emitter_fingerprint.sh", "regen_bios.sh", "compile_overlays.py", "embed_spirv.py",
)}
LICENSES = {
    "psxrecomp/LICENSE", "psxrecomp/THIRD_PARTY_ATTRIBUTION.md", "recomp-ui/LICENSE",
    "psxrecomp/bios/OpenBIOS.LICENSE", f"{MACOS}/bios/OpenBIOS.LICENSE",
    "psxrecomp/lib/recomp-net/LICENSE", "psxrecomp/lib/retcomm-rbengine/LICENSE",
    "psxrecomp/recompiler/lib/ELFIO/LICENSE.txt", "psxrecomp/recompiler/lib/fmt/LICENSE.rst",
    "psxrecomp/recompiler/lib/rabbitizer/LICENSE", "psxrecomp/recompiler/lib/toml11/LICENSE",
    "psxrecomp/runtime/licenses/libchdr-NOTICES.txt", "recomp-ui/src/third_party/imgui/LICENSE.txt",
    "recomp-ui/assets/common/fonts/NOTICE.md", "recomp-ui/assets/common/img/NOTICE.md",
}
REQUIRED = (PROJECT - {"disc_probe.json", "disc_probe_us.json"}) | TOOLS | LICENSES | NATIVE | {
    "README-SETUP.txt", "psx_game_version.txt", f"{CONTENTS}/Info.plist",
    f"{MACOS}/psx_game_version.txt", f"{MACOS}/{APP_CONFIG}", f"{MACOS}/game_options.toml",
    BIOS_SOURCE, BIOS_APP, HOST_SOURCE, RUNTIME_SOURCE, HID_SOURCE, DEPS,
    "psxrecomp/.gitignore", "psxrecomp/psxrecomp_cli.py", "psxrecomp/retcomm-sdk.json",
    "psxrecomp/bios/OpenBIOS.toml", "psxrecomp/bios/SCPH1001.toml",
    "psxrecomp/cmake/psx_dependency_archive.cmake", "psxrecomp/runtime/runtime.cmake",
    "psxrecomp/recompiler/CMakeLists.txt", "psxrecomp/recompiler/src/config_loader.cpp",
    "psxrecomp/recompiler/src/ps1_exe_parser.cpp", "psxrecomp/recompiler/seeds/openbios_elf_seeds.json",
    "psxrecomp/recompiler/tests/emitter_directive_line_test.cpp",
    "psxrecomp/lib/recomp-net/CMakeLists.txt", "psxrecomp/lib/retcomm-rbengine/CMakeLists.txt",
    "recomp-ui/recomp_ui.cmake", "recomp-ui/cmake/recomp_ui_assets.cmake", "recomp-ui/cmake/recomp_gl.cmake",
    "seeds/ghidra_funcs.txt", "seeds/ghidra_funcs_us.txt", "seeds/ghidra_funcs_japan.txt",
}
# Keep C/C++ test inputs (the emitter CMake fallback references some even with
# BUILD_TESTING=OFF), but not their test-only data or development tooling.
OMIT = (
    "psxrecomp/runtime/tests/fixtures/", "psxrecomp/runtime/tests/test_dir/",
    "psxrecomp/recompiler/lib/ELFIO/tests/", "psxrecomp/recompiler/lib/ELFIO/doc/",
    "psxrecomp/recompiler/lib/ELFIO/examples/", "psxrecomp/recompiler/lib/fmt/doc/",
    "psxrecomp/recompiler/lib/fmt/test/", "psxrecomp/recompiler/lib/toml11/tests/",
    *(f"psxrecomp/lib/{lib}/{part}/" for lib in ("recomp-net", "retcomm-rbengine")
      for part in ("tests", "docs", "examples", "tools")),
)
SOURCE_TREES = (
    "src/", "seeds/", "mods/preloaded/",
    "psxrecomp/assets/", "psxrecomp/bios/", "psxrecomp/cmake/", "psxrecomp/host/",
    "psxrecomp/lib/", "psxrecomp/mods/", "psxrecomp/recompiler/", "psxrecomp/runtime/",
    "recomp-ui/assets/common/", "recomp-ui/assets/consoles/psx/", "recomp-ui/cmake/", "recomp-ui/src/",
)
FONT_ASSETS = ("LatoLatin-Regular.ttf", "LatoLatin-Bold.ttf", "OpenMoji-black-glyf.ttf", "NotoSansSymbols2-Regular.ttf")
IMAGE_ASSETS = ("brand_mark.tga", "verdict_ok.tga", "verdict_warn.tga", "verdict_bad.tga", "verdict_none.tga",
                "flags.png", "pad_analog.tga", "pad_digital.tga", "memcard.tga", "brand_psx.tga")
APP_ASSETS = {*(f"assets/fonts/{name}" for name in FONT_ASSETS),
              *(f"assets/img/{name}" for name in IMAGE_ASSETS), "assets/psxrecomp.ico", "assets/psxrecomp.png"}
FORBIDDEN_EXT = set(".7z .a .app .bin .car .ccd .chd .cso .cue .daa .dat .dmg .dll .dylib .ecm .elf .exe .gz .img .iso .ips .mcd .mcr .mdf .mds .nrg .o .obj .pak .pbp .ppf .raw .rom .sav .sbi .so .srm .sqlite .state .sub .tar .toc .vmp .xz .zip".split())
FORBIDDEN_DIR = {".git", "__pycache__", "disc", "discs", "generated", "installed", "memcards", "save", "saves"}
FORBIDDEN_FILES = {"bios.cfg", "disc.cfg", "selected_executable.txt", "settings.toml", "state.toml", "state.toml.tmp"}
MAGICS = (b"\x7fELF", b"MZ", b"PS-X EXE", b"MComprHD", b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf",
          b"\xbe\xba\xfe\xca", b"\xbf\xba\xfe\xca", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe",
          b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"!<arch>\n", b"PE\0\0", b"\0asm", b"PK\x03\x04")
VERSION_RE = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
                        r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?")


class PackageError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise PackageError(message)


def version(raw):
    normalized = raw.strip().removeprefix("v")
    require(VERSION_RE.fullmatch(normalized), f"invalid version {raw!r} (want X.Y.Z or vX.Y.Z)")
    return normalized


def command(*args, cwd=None):
    result = subprocess.run(args, cwd=cwd, check=False, capture_output=True)
    require(result.returncode == 0,
            f"{Path(args[0]).name} failed ({result.returncode}): {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def regular(base, rel):
    path = base / rel
    require(path.is_file() and path.resolve() == path, f"missing or symlinked file: {rel} ({base})")
    return path


def copy(base, rel, stage, dest=None):
    path = regular(base, rel)
    target = stage / (dest or rel)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(path, target)
    target.chmod(0o755 if path.stat().st_mode & stat.S_IXUSR else 0o644)


def tracked_source(rel, libchdr):
    if rel in PROJECT | TOOLS | {"psxrecomp/.gitignore", "psxrecomp/psxrecomp_cli.py", "psxrecomp/LICENSE",
                                 "psxrecomp/THIRD_PARTY_ATTRIBUTION.md", "psxrecomp/CMakeLists.txt",
                                 "recomp-ui/recomp_ui.cmake", "recomp-ui/LICENSE", DEPS, libchdr}:
        return True
    return (rel.startswith(SOURCE_TREES) and not rel.startswith(OMIT)
            and rel not in {"recomp-ui/src/proto_main.c", "psxrecomp/runtime/tests/test_card_synth.mcd"}
            and not any(part.startswith(".") for part in PurePosixPath(rel).parts))


def source_inventory(root):
    pin_lines = [line.split() for line in regular(root, DEPS).read_text().splitlines()
                 if line.startswith("psx_libchdr ")]
    require(len(pin_lines) == 1 and len(pin_lines[0]) == 4, "missing/ambiguous libchdr dependency pin")
    _, libchdr_name, libchdr_sha, _ = pin_lines[0]
    require(re.fullmatch(r"libchdr-[0-9a-f]+\.tar\.gz", libchdr_name)
            and re.fullmatch(r"[0-9a-f]{64}", libchdr_sha), "invalid libchdr dependency pin")
    libchdr = f"psxrecomp/third_party/{libchdr_name}"
    tracked = command("git", "ls-files", "--cached", "--recurse-submodules", "-z",
                      cwd=root).decode().split("\0")
    files = sorted({rel for rel in tracked if tracked_source(rel, libchdr)})
    return files, libchdr, libchdr_sha


def source_digest(root, files):
    # Hash identical allowlisted names and bytes at configure, before link
    # and from the copies that will actually be packaged.
    digest = hashlib.sha256()
    for rel in files:
        digest.update(rel.encode("utf-8") + b"\0")
        with regular(root, rel).open("rb") as source:
            digest.update(hashlib.file_digest(source, "sha256").digest())
    return digest.hexdigest()


def verify_setup_host(stage, work, digest):
    binary = regular(stage, HOST)
    stamp = SOURCE_STAMP_PREFIX + digest.encode("ascii") + b"\0"
    require(stamp in binary.read_bytes(),
            "setup host source provenance mismatch; reconfigure and rebuild with BR2_SETUP_RELEASE_PROVENANCE=ON")
    # Probe the validated staged app, not the build-tree binary. A private
    # app copy keeps any probe side effects out of the release.
    smoke = work / "headless-probe"
    smoke.mkdir()
    shutil.copytree(stage / f"{APP_NAME}.app", smoke / f"{APP_NAME}.app")
    env = {"HOME": str(smoke), "TMPDIR": str(smoke), "PATH": "/usr/bin:/bin", "LC_ALL": "C"}
    try:
        result = subprocess.run([smoke / HOST, "--headless"], cwd=smoke,
                                env=env, capture_output=True, timeout=30)
    except subprocess.TimeoutExpired as error:
        raise PackageError("staged USA setup host headless probe timed out") from error
    require(result.returncode == 1 and SETUP_NOTICE in result.stderr,
            f"staged executable is not the BIOS-free USA setup host (headless exit {result.returncode})")


def verify_native(path):
    with path.open("rb") as file:
        header = file.read(16)
    require(len(header) == 16 and struct.unpack("<IIII", header) == (0xFEEDFACF, 0x0100000C, 0, 2),
            f"expected a thin macOS arm64 Mach-O executable: {path.name}")
    require(path.stat().st_mode & stat.S_IXUSR, f"not executable: {path.name}")
    libs = command("/usr/bin/otool", "-L", path).decode().splitlines()[1:]
    for line in libs:
        library = line.strip().split(" (compatibility version ", 1)[0]
        require(library.startswith(("/usr/lib/", "/System/Library/")),
                f"non-system runtime library in {path.name}: {library}")
    # codesign interprets a binary under Contents/MacOS as an entire app and
    # demands a resource seal. Verify its standalone signature on an identical
    # private copy instead; this setup host writes user state into its bundle.
    with tempfile.TemporaryDirectory(prefix="br2-signature-") as tmp:
        standalone = Path(tmp) / path.name
        shutil.copy(path, standalone)
        command("/usr/bin/codesign", "--verify", "--strict", standalone)


def verify_content(stage, rel, libchdr, libchdr_sha):
    p = regular(stage, rel)
    parts = PurePosixPath(rel.lower()).parts
    name = parts[-1]
    require(not any(part in FORBIDDEN_DIR or part.startswith(("saves-", "build-")) for part in parts[:-1]
                    if part != "generated" or "/lib/rabbitizer/" not in rel)
            and name not in FORBIDDEN_FILES and not ("build" in parts[:-1] and rel not in NATIVE),
            f"forbidden release path: {rel}")
    if rel in NATIVE:
        verify_native(p)
        return
    data = p.read_bytes()
    if rel in {BIOS_SOURCE, BIOS_APP}:
        require(hashlib.sha256(data).hexdigest() == OPENBIOS_SHA, f"OpenBIOS SHA-256 mismatch: {rel}")
        return
    if rel == libchdr:
        require(hashlib.sha256(data).hexdigest() == libchdr_sha, f"libchdr SHA-256 mismatch: {rel}")
        return
    require(p.suffix.lower() not in FORBIDDEN_EXT and not data.startswith(MAGICS),
            f"forbidden release payload: {rel}")
    if p.suffix.lower() in {".png", ".gif", ".ico", ".tga", ".ttf", ".tif", ".icns"}:
        require(rel.startswith(("assets/", "psxrecomp/assets/", "recomp-ui/assets/",
                                f"{MACOS}/assets/", f"{RESOURCES}/assets/"))
                or rel == f"{RESOURCES}/AppIcon.icns", f"unexpected binary asset: {rel}")
        return
    require(b"\0" not in data, f"unexpected binary data: {rel}")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise PackageError(f"unexpected non-text data: {rel}") from error


def write_zip(stage, zip_path, files):
    # Explicit ZIP metadata: no symlinks, executable bits survive extraction,
    # sources are writable, and file timestamps/order do not vary between runs.
    with zipfile.ZipFile(zip_path, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for rel in sorted(files):
            path = stage / rel
            member = zipfile.ZipInfo(rel)
            member.create_system = 3  # Unix mode bits, even on other extractors.
            member.external_attr = (stat.S_IFREG | stat.S_IMODE(path.stat().st_mode)) << 16
            member.compress_type = zipfile.ZIP_DEFLATED
            with path.open("rb") as source, archive.open(member, "w") as sink:
                shutil.copyfileobj(source, sink)
    with zipfile.ZipFile(zip_path) as archive:
        require(set(archive.namelist()) == files and archive.testzip() is None,
                "ZIP inventory or CRC does not match the validated staging tree")


def make_icon(build, stage, work):
    iconset = work / "AppIcon.iconset"
    iconset.mkdir()
    png = regular(build, "assets/psxrecomp.png")
    for size in (16, 32, 128, 256, 512):
        for scale, suffix in ((1, ""), (2, "@2x")):
            pixels = str(size * scale)
            command("/usr/bin/sips", "-z", pixels, pixels, png, "--out", iconset / f"icon_{size}x{size}{suffix}.png")
    command("/usr/bin/iconutil", "-c", "icns", iconset, "-o", stage / RESOURCES / "AppIcon.icns")


def package(root, build, emitters, out):
    ver = version(os.environ.get("RELEASE_VERSION") or regular(root, "VERSION").read_text())
    stamp = version(regular(build, "psx_game_version.txt").read_text())
    require(stamp == ver, f"binary stamp {stamp} does not match release version {ver}")
    destination = out / f"br2-{ver}-macos-arm64.zip"
    require(not os.path.lexists(destination), f"output already exists: {destination}")

    cache = set(regular(build, "CMakeCache.txt").read_text().splitlines())
    for key, kind, value in (("PSXRECOMP_FORCE_SETUP_HOST", "BOOL", "ON"), ("PSX_SETUP_WIZARD", "BOOL", "ON"),
                             ("CMAKE_HOME_DIRECTORY", "INTERNAL", root), ("PSXRECOMP_ROOT", "PATH", root / "psxrecomp")):
        require(f"{key}:{kind}={value}" in cache, f"require {key}={value} in this build's CMake cache")
    # FORCE_SETUP_HOST suppresses game C but does not suppress generated BIOS
    # backends. Never touch a developer's private tree: refuse it entirely.
    require(not os.path.lexists(root / "psxrecomp/generated"),
            "generated BIOS sources present; build from a fresh disposable checkout")
    for name in EMITTERS:
        regular(emitters, name)  # don't let the shared SDK stager fall back to another build

    source_files, libchdr, libchdr_sha = source_inventory(root)

    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".br2-setup-", dir=out) as temp:
        work = Path(temp)
        stage = work / "payload"
        stage.mkdir()
        for rel in source_files:
            copy(root, rel, stage)
            # Validate before SDK staging, which otherwise silently removes
            # SCPH1001.BIN and could conceal an unsafe tracked input.
            verify_content(stage, rel, libchdr, libchdr_sha)
        staged_source_digest = source_digest(stage, source_files)
        # Verify both exact patched sources in the staged, metadata-free tree.
        # A player rebuild must not depend on applying any developer overlay.
        checked = subprocess.run(
            ["sh", SCRIPTS / "macos/apply-setup-host-overlay.sh",
             "--check-applied", stage / "psxrecomp"],
            capture_output=True,
        )
        require(checked.returncode == 0,
                "staged sources do not have the complete macOS overlay: "
                + checked.stderr.decode(errors="replace").strip())
        host_mtime = regular(build, EXE).stat().st_mtime_ns
        for source in (HOST_SOURCE, RUNTIME_SOURCE, HID_SOURCE):
            regular(stage, source)
            require(regular(root, source).stat().st_mtime_ns <= host_mtime,
                    f"{source}: source is newer than the setup executable; rebuild before packaging")

        copy(build, EXE, stage, HOST)
        # CMake copies PNG/fonts/art on macOS, but stages ICO only on Windows.
        # Reuse the validated project ICO; keep other assets from this build.
        for asset in sorted(APP_ASSETS):
            source = stage if asset == "assets/psxrecomp.ico" else build
            copy(source, asset, stage, f"{MACOS}/{asset}")
            # Real duplicated files: Finder and third-party ZIP extractors need
            # not support Unix symlinks for SDL_GetBasePath's Resources lookup.
            copy(source, asset, stage, f"{RESOURCES}/{asset}")
        for name in ("bios/openbios.bin", "bios/OpenBIOS.LICENSE"):
            copy(build, name, stage, f"{MACOS}/{name}")
        for name in (APP_CONFIG, "game_options.toml"):
            copy(stage, name, stage, f"{MACOS}/{name}")
        mods = build / "mods/bundled"
        require(mods.is_dir() and mods.resolve() == mods, "missing or symlinked build mods/bundled")
        manifests = list(mods.glob("*/*/manifest.toml"))
        require(manifests, "no build-produced bundled mod manifests")
        for path in sorted(mods.rglob("*")):
            require(not path.is_symlink(), f"symlink in build mods/bundled: {path.name}")
            if not path.is_dir():
                rel = path.relative_to(build).as_posix()
                copy(build, rel, stage, f"{MACOS}/{rel}")
        command(sys.executable, regular(root, "psxrecomp/tools/mod_channel_filter.py"),
                stage / "mods/preloaded/packages", stage / MACOS / "mods/bundled")
        command("bash", regular(root, "psxrecomp/tools/stage_setup_sdk.sh"), "--stage", stage,
                "--framework", root / "psxrecomp", "--recompiler-build", emitters, "--allow-no-toolchain",
                "--host-exe", stage / HOST, cwd=root)

        for name in ("VERSION", "psx_game_version.txt", f"{MACOS}/psx_game_version.txt"):
            (stage / name).write_text(ver + "\n", encoding="utf-8")
        make_icon(build, stage, work)
        core_version = re.split(r"[-+]", ver, maxsplit=1)[0]
        (stage / CONTENTS / "Info.plist").write_bytes(plistlib.dumps({
            "CFBundleExecutable": EXE, "CFBundleIdentifier": "com.fabzter.bloodyroar2recompiled.setup",
            "CFBundleName": APP_NAME, "CFBundleDisplayName": APP_NAME, "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": core_version, "CFBundleVersion": core_version,
            "BR2ReleaseVersion": ver, "CFBundleIconFile": "AppIcon.icns", "LSMinimumSystemVersion": "12.0",
            "LSApplicationCategoryType": "public.app-category.games", "NSHighResolutionCapable": True,
        }))
        (stage / "README-SETUP.txt").write_text(f"""Bloody Roar II Recompiled {ver} — Apple Silicon setup host

This ZIP is not a precompiled game. It does not contain game code, a disc
image, or a retail PlayStation BIOS. It includes the redistributable OpenBIOS.

1. Extract the entire ZIP to a writable folder. Keep the .app next to
   game_us.toml and psxrecomp/; do not move just the .app to Applications.
2. Install Python 3 and Apple's Command Line Tools (xcode-select --install).
   First setup needs a working compiler and may download pinned dependencies
   and the CMake/Ninja tools. The macOS toolchain uses Apple's system clang.
3. Open {APP_NAME}.app in Finder or launch it from Quiver. This setup host
   targets USA (SCUS-94424): provide a dump of your own matching disc.
4. Choose Generate & rebuild. Game and BIOS code are generated locally; the
   finished game is built as build-release-usa/{EXE}. Keep
   the whole folder together and reopen the setup app to play.

The shipped executable has an ad-hoc signature, not Apple notarization.
macOS can require approval before a downloaded app runs.
""", encoding="utf-8")
        (stage / RESOURCES / "AppIcon.icns").chmod(0o644)
        files = {p.relative_to(stage).as_posix() for p in stage.rglob("*") if not p.is_dir() or p.is_symlink()}
        expected = REQUIRED | {libchdr, f"{RESOURCES}/AppIcon.icns"} | {
            f"{parent}/{asset}" for parent in (MACOS, RESOURCES) for asset in APP_ASSETS
        }
        require(not expected - files, "missing required release files: " + ", ".join(sorted(expected - files)))
        for rel in sorted(files):
            verify_content(stage, rel, libchdr, libchdr_sha)
        for rel in LICENSES | {"LICENSE"}:
            require((stage / rel).stat().st_size, f"empty license or notice: {rel}")
        verify_setup_host(stage, work, staged_source_digest)
        artifact = work / destination.name
        write_zip(stage, artifact, files)
        # Same filesystem, atomic and no clobber even when two packagers race.
        try:
            os.link(artifact, destination)
        except FileExistsError as error:
            raise PackageError(f"output already exists: {destination}") from error
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=SCRIPTS.parent)
    parser.add_argument("--normalize-version")
    digest_mode = parser.add_mutually_exclusive_group()
    digest_mode.add_argument("--source-digest", action="store_true")
    digest_mode.add_argument("--check-source-digest")
    parser.add_argument("build_dir", nargs="?", type=Path)
    parser.add_argument("recompiler_build_dir", nargs="?", type=Path, default=Path("build-recompiler"))
    parser.add_argument("output_dir", nargs="?", type=Path, default=Path("dist"))
    args = parser.parse_args()
    try:
        if args.normalize_version is not None:
            print(version(args.normalize_version))
        elif args.source_digest or args.check_source_digest is not None:
            root = args.source_root.resolve()
            require(not os.path.lexists(root / "generated") and
                    not os.path.lexists(root / "psxrecomp/generated"),
                    "generated game or BIOS sources present; use a fresh disposable release checkout")
            digest = source_digest(root, source_inventory(root)[0])
            if args.source_digest:
                print(digest)
            else:
                require(args.check_source_digest == digest,
                        "setup host source provenance changed since configure; reconfigure before linking")
        elif args.build_dir is None:
            parser.error("build_dir is required for packaging")
        else:
            root = args.source_root.resolve()
            build = (root / args.build_dir).resolve()
            emitters = (root / args.recompiler_build_dir).resolve()
            out = root / args.output_dir
            require(out.resolve() == out, f"output path must not traverse symlinks: {out}")
            print(package(root, build, emitters, out))
    except (PackageError, OSError, UnicodeError, zipfile.BadZipFile) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
