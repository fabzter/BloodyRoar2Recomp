import os
import plistlib
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import tempfile
import unittest
import zipfile


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/package_macos_setup_release.sh"
APP = "Bloody Roar II Setup.app/Contents"
HOST_NAME = "BloodyRoar2_Recompiled_USA"
HOST = f"{APP}/MacOS/{HOST_NAME}"
OPENBIOS = "psxrecomp/bios/openbios.bin"
RUNTIME_SOURCE = "psxrecomp/runtime/src/main.cpp"
HID_SOURCE = "src/platform/psx_macos_hid_rumble.cpp"
VERSION = "2.4.0-rc.1"
ZIP = f"br2-{VERSION}-macos-arm64.zip"
EXCLUDED = (
    "psxrecomp/docs/psx_bios_disasm.txt",
    "psxrecomp/docs/assets/games/still.png",
    "psxrecomp/tools/aot_overlay_spike/analyze.py",
    "psxrecomp/runtime/tests/fixtures/memcards/card.mcd",
    "psxrecomp/recompiler/lib/ELFIO/tests/elf_examples/legacy.so",
    "recomp-ui/test_data/demo.rom",
    "recomp-ui/assets/consoles/genesis/img/boxart_sonic1.tga",
)


def run(*args, cwd=None, **kwargs):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, **kwargs)


@unittest.skipUnless(platform.system() == "Darwin", "requires macOS Mach-O tools")
class SetupReleaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(prefix="br2-release-fixtures-")
        cls.addClassCleanup(temp.cleanup)
        cls.base = Path(temp.name).resolve()
        cls.binary = cls.base / "fixture-exe"
        run("/usr/bin/clang", "-target", "arm64-apple-macos12", "-x", "c", "-",
            "-o", cls.binary, input=b"int main(void) { return 0; }\n")
        cls.sources = cls.base / "sources"
        cls.sources.mkdir()
        # Use the pinned tracked files, not a local release or private build tree.
        tracked = run("git", "ls-files", "--recurse-submodules", "-z", cwd=ROOT).stdout
        for item in tracked.decode().split("\0"):
            if item and item.startswith(("psxrecomp/", "recomp-ui/", "assets/", "seeds/", "src/", "mods/")):
                if "/docs/" in item or item in EXCLUDED:
                    continue
                dest = cls.sources / item
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(ROOT / item, dest)
        for item in ("CMakeLists.txt", "LICENSE", "VERSION", "symbols.toml", "psx_symbols.h",
                     "codegen_setup.c", "codegen_setup.h", "codegen_setup_us.c", "codegen_setup_japan.c",
                     "catalog_identity.json", "catalog_identity_us.json", "catalog_identity_japan.json",
                     "framework_pins.txt", "game.toml", "game_us.toml", "game_japan.toml", "game_options.toml"):
            shutil.copy(ROOT / item, cls.sources / item)
        # This explicit fixture input also works before the new file is staged
        # in the project under test; the fixture itself packages tracked files.
        (cls.sources / HID_SOURCE).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / HID_SOURCE, cls.sources / HID_SOURCE)
        for name in ("host/psxrecomp_codegen_host.c", "runtime/src/main.cpp"):
            original = run("git", "show", f"HEAD:{name}", cwd=ROOT / "psxrecomp").stdout
            (cls.sources / "psxrecomp" / name).write_bytes(original)
        run("sh", ROOT / "scripts/macos/apply-setup-host-overlay.sh", cls.sources / "psxrecomp")
        for rel in EXCLUDED:
            p = cls.sources / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("intentionally excluded\n")
        run("git", "init", "-q", cls.sources)
        run("git", "add", "-f", ".", cwd=cls.sources)
        cls.digest = run("bash", SCRIPT, "--source-root", cls.sources,
                         "--source-digest", text=True).stdout.strip()
        cls.setup_binary = cls.base / "fixture-setup"
        cls.wrong_host = cls.base / "fixture-wrong-host"
        cls.compile_host(cls.setup_binary, 1)
        cls.compile_host(cls.wrong_host, 0)

    @classmethod
    def compile_host(cls, path, code):
        # Behavioral fixture: ensure we're running the app's bytes with
        # --headless, while testing the same embedded stamp linker contract.
        run("/usr/bin/clang", "-target", "arm64-apple-macos12", "-Wl,-dead_strip",
            "-x", "c", "-", "-o", path, input=f'''#include <stdio.h>
#include <string.h>
__attribute__((used)) static const char stamp[] = "BR2_MACOS_SETUP_SOURCE_V1:{cls.digest}";
int main(int argc, char **argv) {{
    if (argc != 2 || strcmp(argv[1], "--headless") != 0
        || strstr(argv[0], "Bloody Roar II Setup.app/Contents/MacOS/") == NULL) return 2;
    fputs("This executable is the first-run setup host (no game/BIOS code linked).\\n", stderr);
    return {code};
}}
'''.encode())

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="br2-setup-test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "fixture checkout with spaces"
        shutil.copytree(self.sources, self.root)
        run("git", "add", "-f", ".", cwd=self.root)
        self.build = self.root / "build-fixture"
        self.build.mkdir()
        self.emitters = self.root / "build-emitters-fixture"
        self.emitters.mkdir()
        self.out = self.root / "dist"
        self.out.mkdir()
        (self.out / "stage-setup-macos-arm64").mkdir()
        (self.out / "stage-setup-macos-arm64/sentinel").write_text("keep me")
        (self.out / "unrelated.zip").write_bytes(b"also keep me")
        shutil.copy(self.setup_binary, self.build / HOST_NAME)
        for name in ("psxrecomp-game", "psxrecomp-bios"):
            shutil.copy(self.binary, self.emitters / name)
        self.cache = self.build / "CMakeCache.txt"
        self.cache.write_text(
            f"CMAKE_HOME_DIRECTORY:INTERNAL={self.root}\n"
            f"PSXRECOMP_ROOT:PATH={self.root}/psxrecomp\n"
            "PSXRECOMP_FORCE_SETUP_HOST:BOOL=ON\nPSX_SETUP_WIZARD:BOOL=ON\n"
        )
        (self.build / "psx_game_version.txt").write_text(VERSION + "\n")
        for source, dest in (("common/fonts", "fonts"), ("common/img", "img"), ("consoles/psx/img", "img")):
            shutil.copytree(self.root / "recomp-ui/assets" / source,
                            self.build / "assets" / dest, dirs_exist_ok=True)
        shutil.copy(self.root / "assets/psxrecomp.png", self.build / "assets")
        (self.build / "bios").mkdir()
        for name in ("openbios.bin", "OpenBIOS.LICENSE"):
            shutil.copy(self.root / "psxrecomp/bios" / name, self.build / "bios")
        shutil.copytree(self.root / "mods/preloaded/packages", self.build / "mods/bundled")
        (self.build / "mods/state.toml").write_text("private state")
        (self.build / "disc.cfg").write_text("private path")
        (self.build / "generated").mkdir()
        (self.build / "generated/game_full.c").write_text("local generated code")

    def package(self, version="v" + VERSION):
        return subprocess.run(
            ["bash", SCRIPT, "--source-root", self.root, self.build, self.emitters, self.out],
            env={**os.environ, "RELEASE_VERSION": version}, capture_output=True, text=True,
        )

    def assert_failed(self, expected, version="v" + VERSION):
        result = self.package(version)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(expected, result.stderr)
        self.assertFalse((self.out / ZIP).exists())
        self.assertEqual((self.out / "stage-setup-macos-arm64/sentinel").read_text(), "keep me")

    def test_packages_only_setup_host_and_retains_rebuild_inputs(self):
        original_version = (self.root / "VERSION").read_bytes()
        build_payload = (self.build / HOST_NAME).read_bytes()
        result = self.package()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "VERSION").read_bytes(), original_version)
        self.assertEqual((self.out / "unrelated.zip").read_bytes(), b"also keep me")
        self.assertEqual((self.out / "stage-setup-macos-arm64/sentinel").read_text(), "keep me")
        self.assertEqual((self.build / "mods/state.toml").read_text(), "private state")
        self.assertEqual((self.build / "disc.cfg").read_text(), "private path")
        with zipfile.ZipFile(self.out / ZIP) as archive:
            paths = set(archive.namelist())
            self.assertIsNone(archive.testzip())
            self.assertEqual(archive.read(HOST), build_payload)
            self.assertTrue((archive.getinfo(HOST).external_attr >> 16) & stat.S_IXUSR)
            metadata = plistlib.loads(archive.read(f"{APP}/Info.plist"))
            self.assertEqual(metadata["CFBundleExecutable"], HOST_NAME)
            self.assertEqual(metadata["CFBundleIdentifier"], "com.fabzter.bloodyroar2recompiled.setup")
            self.assertEqual(metadata["CFBundlePackageType"], "APPL")
            self.assertEqual(metadata["CFBundleShortVersionString"], "2.4.0")
            self.assertEqual(metadata["BR2ReleaseVersion"], VERSION)
            self.assertEqual(archive.read("VERSION"), (VERSION + "\n").encode())
            info = archive.read("README-SETUP.txt").decode()
            self.assertIn("Generate & rebuild", info)
            self.assertIn("USA (SCUS-94424)", info)
            self.assertIn("build-release-usa/", info)
            self.assertNotIn("SLES-01722", info)
            usa_config = (self.root / "game_us.toml").read_bytes()
            self.assertEqual(archive.read("game_us.toml"), usa_config)
            self.assertEqual(archive.read(f"{APP}/MacOS/game_us.toml"), usa_config)
            self.assertNotIn(f"{APP}/MacOS/game.toml", paths)
            self.assertNotIn(f"{APP}/MacOS/BloodyRoar2_Recompiled", paths)
            self.assertEqual(archive.read("codegen_setup_us.c"),
                             (self.root / "codegen_setup_us.c").read_bytes())
            self.assertNotIn("README.md", paths)
            ico = (self.root / "assets/psxrecomp.ico").read_bytes()
            for prefix in ("", f"{APP}/MacOS/", f"{APP}/Resources/"):
                self.assertEqual(archive.read(f"{prefix}assets/psxrecomp.ico"), ico)
            self.assertEqual(archive.read(OPENBIOS), archive.read(f"{APP}/MacOS/bios/openbios.bin"))
            self.assertEqual(archive.read("psxrecomp/host/psxrecomp_codegen_host.c"),
                             (self.root / "psxrecomp/host/psxrecomp_codegen_host.c").read_bytes())
            self.assertIn("_NSGetExecutablePath", archive.read("psxrecomp/host/psxrecomp_codegen_host.c").decode())
            for name in (RUNTIME_SOURCE, HID_SOURCE):
                self.assertEqual(archive.read(name), (self.root / name).read_bytes())
            required = {"game.toml", "LICENSE", "psx_symbols.h", "psxrecomp/psxrecomp_cli.py",
                        "psxrecomp/recompiler/tests/emitter_directive_line_test.cpp",
                        f"{APP}/MacOS/assets/fonts/LatoLatin-Regular.ttf",
                        f"{APP}/Resources/assets/fonts/LatoLatin-Regular.ttf",
                        f"{APP}/MacOS/mods/bundled/br2.enhancement.turbo/1.0.0/manifest.toml"}
            self.assertFalse(required - paths, required - paths)
            self.assertFalse(paths.intersection(EXCLUDED))
            self.assertFalse(any(x in p for p in paths for x in ("/state.toml", "disc.cfg", "generated/game_full.c")))
        extract = self.root / "fresh extraction"
        run("/usr/bin/unzip", "-q", self.out / ZIP, "-d", extract)
        result = subprocess.run([extract / HOST, "--headless"], cwd=extract, capture_output=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(b"This executable is the first-run setup host", result.stderr)

    def test_rebuild_source_keeps_conditional_vulkan_shader_tool(self):
        result = self.package()
        self.assertEqual(result.returncode, 0, result.stderr)
        with zipfile.ZipFile(self.out / ZIP) as archive:
            self.assertIn("psxrecomp/tools/embed_spirv.py", archive.namelist())

    def test_existing_zip_is_not_replaced(self):
        sentinel = self.out / ZIP
        sentinel.write_bytes(b"not owned by packager")
        result = self.package()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already exists", result.stderr)
        self.assertEqual(sentinel.read_bytes(), b"not owned by packager")

    def test_rejects_non_setup_build(self):
        self.cache.write_text(self.cache.read_text().replace("FORCE_SETUP_HOST:BOOL=ON", "FORCE_SETUP_HOST:BOOL=OFF"))
        self.assert_failed("PSXRECOMP_FORCE_SETUP_HOST=ON")

    def test_rejects_existing_generated_bios_without_deleting_it(self):
        generated = self.root / "psxrecomp/generated"
        generated.mkdir()
        backend = generated / "SCPH1001_full.c"
        backend.write_text("private BIOS-derived code")
        self.assert_failed("generated BIOS sources")
        self.assertEqual(backend.read_text(), "private BIOS-derived code")

    def test_rejects_source_changed_after_host_was_built(self):
        host = self.build / HOST_NAME
        source = self.root / "psxrecomp/host/psxrecomp_codegen_host.c"
        later = host.stat().st_mtime_ns + 2_000_000_000
        os.utime(source, ns=(later, later))
        self.assert_failed("source is newer than")

    def test_rejects_non_overlay_source_changes_even_with_same_mtime(self):
        source = self.root / "codegen_setup_us.c"
        previous = source.stat()
        source.write_bytes(source.read_bytes() + b"\n/* changed after linking */\n")
        os.utime(source, ns=(previous.st_atime_ns, previous.st_mtime_ns))
        self.assert_failed("source provenance")

    def test_rejects_a_different_binary_with_the_same_version_sidecar(self):
        shutil.copy(self.binary, self.build / HOST_NAME)
        self.assert_failed("source provenance")

    def test_rejects_wrong_headless_behavior_even_with_matching_provenance(self):
        shutil.copy(self.wrong_host, self.build / HOST_NAME)
        self.assert_failed("not the BIOS-free USA setup host")

    def test_rejects_unpatched_sources(self):
        run("git", "apply", "-R", "--directory=psxrecomp", ROOT / "scripts/macos/setup-host-compat.patch",
            cwd=self.root)
        self.assert_failed("macOS overlay")

    def test_rejects_unpatched_runtime(self):
        run("git", "apply", "-R", "--directory=psxrecomp", ROOT / "scripts/macos/runtime-compat.patch",
            cwd=self.root)
        self.assert_failed("macOS overlay")

    def test_rejects_missing_backend_source(self):
        (self.root / HID_SOURCE).unlink()
        self.assert_failed(HID_SOURCE)

    def test_rejects_invalid_version_and_a_stale_stamp(self):
        self.assert_failed("invalid version", "../7.0")
        self.assert_failed("binary stamp", "2.4.1")

    def test_rejects_missing_asset_or_license(self):
        (self.build / "assets/fonts/LatoLatin-Regular.ttf").unlink()
        self.assert_failed("LatoLatin-Regular.ttf")
        shutil.copy(self.root / "recomp-ui/assets/common/fonts/LatoLatin-Regular.ttf", self.build / "assets/fonts")
        (self.root / "psxrecomp/lib/recomp-net/LICENSE").unlink()
        self.assert_failed("psxrecomp/lib/recomp-net/LICENSE")

    def test_rejects_modified_openbios(self):
        (self.build / "bios/openbios.bin").write_bytes(b"not OpenBIOS")
        self.assert_failed("OpenBIOS SHA-256")

    def test_rejects_retail_bios_before_sdk_can_silently_drop_it(self):
        rel = "psxrecomp/bios/SCPH1001.BIN"
        (self.root / rel).write_bytes(b"fake retail BIOS")
        run("git", "add", "-f", rel, cwd=self.root)
        self.assert_failed(rel)
        self.assertEqual((self.root / rel).read_bytes(), b"fake retail BIOS")

    def test_rejects_forbidden_files_and_renamed_binaries(self):
        for rel, data in (("src/mystery.txt", b"\x7fELF"), ("src/macho.c", self.binary.read_bytes()),
                          ("src/pe.dat", b"MZ"), ("src/snapshot.mcr", b"fake save"),
                          ("src/image.CHD", b"fake disc"), ("src/hidden.dat", b"PS-X EXE"),
                          ("src/SCPH-1001.BIN", b"fake BIOS"), ("src/generated/title_full.c", b"gen")):
            with self.subTest(rel=rel):
                p = self.root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
                run("git", "add", "-f", rel, cwd=self.root)
                self.assert_failed(rel)
                run("git", "rm", "-f", "--", rel, cwd=self.root)

    def test_rejects_symlinked_source_file(self):
        p = self.root / "src/redirected.txt"
        p.symlink_to(self.out / "unrelated.zip")
        run("git", "add", "-f", str(p), cwd=self.root)
        self.assert_failed("src/redirected.txt")


RUNTIME_STUB = r"""
# Minimal stand-in for psxrecomp/runtime/runtime.cmake. It mirrors the
# GEN_MARKER/FORCE_SETUP_HOST/REQUIRE_GAME_C contract that selects a full
# runtime target versus a setup host, without fetching dependencies.
option(PSXRECOMP_FORCE_SETUP_HOST
    "Build without linking game C even if generated/ exists" OFF)
option(PSXRECOMP_REQUIRE_GAME_C
    "Fail configure if generated game C is missing" OFF)
if(BPE_FORCE_SETUP_HOST)
    set(PSXRECOMP_FORCE_SETUP_HOST ON CACHE BOOL "" FORCE)
endif()
if(BPE_REQUIRE_GAME_C)
    set(PSXRECOMP_REQUIRE_GAME_C ON CACHE BOOL "" FORCE)
endif()

function(psxrecomp_add_game_runtime target)
    set(options ENABLE_NETPLAY_IF_PRESENT ENABLE_SETUP_WIZARD)
    set(oneValueArgs GEN_MARKER GEN_FULL_FALLBACK VERSION_FILE
        CODEGEN_SETUP_INCLUDE_DIR NETPLAY_LOBBY_URL)
    set(multiValueArgs GEN_FULL_GLOB CODEGEN_SETUP_SOURCES EXTRAS_SOURCES)
    cmake_parse_arguments(PSXG "${options}" "${oneValueArgs}" "${multiValueArgs}" ${ARGN})
    if(NOT PSXG_GEN_MARKER)
        message(FATAL_ERROR "psxrecomp_add_game_runtime: GEN_MARKER is required")
    endif()
    if(IS_ABSOLUTE "${PSXG_GEN_MARKER}")
        set(_marker "${PSXG_GEN_MARKER}")
    else()
        set(_marker "${CMAKE_CURRENT_SOURCE_DIR}/${PSXG_GEN_MARKER}")
    endif()
    set(_has_game_c FALSE)
    if(EXISTS "${_marker}" AND NOT PSXRECOMP_FORCE_SETUP_HOST)
        set(_has_game_c TRUE)
    endif()
    if(PSXRECOMP_REQUIRE_GAME_C AND NOT _has_game_c)
        message(FATAL_ERROR
            "PSXRECOMP_REQUIRE_GAME_C=ON but ${_marker} is missing.")
    endif()
    file(APPEND "${CMAKE_BINARY_DIR}/br2_stub_configure.log"
        "target=${target} game_c=${_has_game_c} marker=${PSXG_GEN_MARKER}\n")
    string(MAKE_C_IDENTIFIER "${target}" _safe_target)
    file(WRITE "${CMAKE_BINARY_DIR}/stub_${_safe_target}.c"
        "int br2_stub_${_safe_target}(void) { return 0; }\n")
    add_library(${target} STATIC "${CMAKE_BINARY_DIR}/stub_${_safe_target}.c")
endfunction()
"""

CLI_REBUILD_FLAGS = (
    "-DBPE_FORCE_SETUP_HOST=OFF",
    "-DPSXRECOMP_FORCE_SETUP_HOST=OFF",
    "-DPSXRECOMP_ALLOW_NO_BIOS=OFF",
    "-DPSXRECOMP_REQUIRE_GAME_C=ON",
)


class CmakeRegionSelectionTest(unittest.TestCase):
    """A packaged region rebuild must configure only regions it generated."""

    def setUp(self):
        if not shutil.which("cmake"):
            self.skipTest("cmake not on PATH")
        temp = tempfile.TemporaryDirectory(prefix="br2-region-configure-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "project"
        (self.root / "psxrecomp/runtime").mkdir(parents=True)
        shutil.copy(ROOT / "CMakeLists.txt", self.root / "CMakeLists.txt")
        (self.root / "VERSION").write_text("0.7.1\n")
        for config in ("game.toml", "game_us.toml", "game_japan.toml",
                       "game_options.toml"):
            (self.root / config).write_text("")
        (self.root / "psxrecomp/runtime/runtime.cmake").write_text(RUNTIME_STUB)
        patched = self.root / "psxrecomp"
        for rel in (RUNTIME_SOURCE, "psxrecomp/host/psxrecomp_codegen_host.c"):
            source = self.root / rel
            source.parent.mkdir(parents=True, exist_ok=True)
            path = source.relative_to(patched).as_posix()
            source.write_bytes(run("git", "show", f"HEAD:{path}", cwd=ROOT / "psxrecomp").stdout)
        run("sh", ROOT / "scripts/macos/apply-setup-host-overlay.sh", patched)
        (self.root / "generated").mkdir()

    def add_generated_region(self, serial):
        (self.root / "generated" / f"{serial}_dispatch.c").write_text(
            "/* generated dispatch fixture */\n")
        (self.root / "generated" / f"{serial}_full_00.c").write_text(
            "/* generated full fixture */\n")

    def configure(self, *flags):
        temp = tempfile.TemporaryDirectory(prefix="br2-region-build-")
        self.addCleanup(temp.cleanup)
        self.build = Path(temp.name)
        return subprocess.run(
            ["cmake", "-S", str(self.root), "-B", str(self.build),
             "-DCMAKE_BUILD_TYPE=Release", *flags],
            capture_output=True, text=True, check=False,
        )

    @staticmethod
    def configured_targets(build):
        log = build / "br2_stub_configure.log"
        if not log.exists():
            return []
        targets = []
        for line in log.read_text().splitlines():
            fields = dict(item.split("=", 1) for item in line.split())
            targets.append(fields["target"])
        return targets

    def test_usa_only_rebuild_does_not_require_eu_game_c(self):
        self.add_generated_region("SCUS_944.24")
        result = self.configure(*CLI_REBUILD_FLAGS)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.configured_targets(self.build),
                         ["psx-runtime-us"])

    def test_eu_only_rebuild_does_not_require_usa_game_c(self):
        self.add_generated_region("SLES_017.22")
        result = self.configure(*CLI_REBUILD_FLAGS)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.configured_targets(self.build),
                         ["psx-runtime"])

    def test_usa_only_rebuild_with_japan_enabled_skips_absent_japan_target(self):
        self.add_generated_region("SCUS_944.24")
        result = self.configure(*CLI_REBUILD_FLAGS, "-DBR2_BUILD_JAPAN=ON")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.configured_targets(self.build), ["psx-runtime-us"])

    def test_require_game_c_still_fails_when_no_region_was_generated(self):
        result = self.configure(*CLI_REBUILD_FLAGS)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("PSXRECOMP_REQUIRE_GAME_C=ON", result.stderr)
        self.assertIn("SLES_017.22_dispatch.c", result.stderr)

    def test_setup_host_tree_without_game_c_configures_both_regions(self):
        result = self.configure(
            "-DPSXRECOMP_FORCE_SETUP_HOST=ON",
            "-DPSXRECOMP_ALLOW_NO_BIOS=ON",
            "-DPSX_SETUP_WIZARD=ON",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.configured_targets(self.build),
                         ["psx-runtime", "psx-runtime-us"])

    @unittest.skipUnless(platform.system() == "Darwin", "Apple-only configure guard")
    def test_macos_rejects_runtime_overlay_without_patched_host(self):
        host = "host/psxrecomp_codegen_host.c"
        (self.root / "psxrecomp" / host).write_bytes(
            run("git", "show", f"HEAD:{host}", cwd=ROOT / "psxrecomp").stdout)
        result = self.configure("-DPSXRECOMP_FORCE_SETUP_HOST=ON")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("pinned macOS overlay", result.stderr)


@unittest.skipUnless(platform.system() == "Darwin", "requires native macOS build scripts")
class LocalMacosScriptTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="br2-local-macos-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_explicit_binary_uses_its_own_sidecars_and_does_not_replace_app(self):
        build = self.root / "different build"
        binary = build / HOST_NAME
        payload = {
            "game_us.toml": b"# USA config from selected build\n",
            "bios/openbios.bin": b"synthetic BIOS fixture",
            "bios/OpenBIOS.LICENSE": b"synthetic license fixture",
            "assets/fonts/LatoLatin-Regular.ttf": b"selected build font",
            "mods/bundled/example/1/manifest.toml": b"# bundled fixture\n",
        }
        for name, data in payload.items():
            path = build / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (build / "mods/state.toml").write_text("private state")
        run("/usr/bin/clang", "-x", "c", "-", "-o", binary,
            input=b"int main(void) { return 0; }\n")
        out = self.root / "dist"
        args = ["bash", ROOT / "scripts/package_macos_app.sh", "--binary", binary, "--out", out]
        env = {**os.environ, "BR2_BUILD_DIR": str(self.root / "wrong sidecar directory")}
        result = subprocess.run(args, env=env, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        app = out / "Bloody Roar II Recompiled (USA).app" / "Contents"
        for name, data in payload.items():
            self.assertEqual((app / "MacOS" / name).read_bytes(), data)
        self.assertEqual((app / "Resources/assets").readlink(), Path("../MacOS/assets"))
        self.assertFalse((app / "MacOS/mods/state.toml").exists())
        sentinel = app / "MacOS/settings.toml"
        sentinel.write_text("keep my settings")
        result = subprocess.run(args, env=env, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(sentinel.read_text(), "keep my settings")

    def test_build_refuses_an_uninitialized_netplay_submodule_before_emitting(self):
        run("git", "init", "-q", self.root)
        scripts = self.root / "scripts"
        scripts.mkdir()
        shutil.copy(ROOT / "scripts/build_macos.sh", scripts)
        framework = self.root / "psxrecomp/runtime/runtime.cmake"
        framework.parent.mkdir(parents=True)
        framework.touch()
        (self.root / ".gitmodules").write_text(
            '[submodule "net"]\n\tpath = psxrecomp/lib/recomp-net\n\turl = ../recomp-net\n')
        run("git", "update-index", "--add", "--cacheinfo",
            "160000,30772f6e78845b937c270e4af869a6b989e91b07,psxrecomp/lib/recomp-net", cwd=self.root)
        result = subprocess.run(["bash", scripts / "build_macos.sh"], capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"submodule is uninitialized", result.stderr)
        self.assertIn(b"psxrecomp/lib/recomp-net", result.stderr)
        self.assertFalse((self.root / "build-recompiler").exists())


if __name__ == "__main__":
    unittest.main()
