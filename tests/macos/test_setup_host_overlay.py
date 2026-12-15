#!/usr/bin/env python3
"""Run with python3 tests/macos/test_setup_host_overlay.py on macOS with CLT/Xcode.

--baseline compiles the same pinned host without applying the overlay (TDD red).
No SDL, game data, SDK downloads, or full game build is required.
"""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


PROJECT = Path(__file__).resolve().parents[2]
PSX = PROJECT / "psxrecomp"
MAC = PROJECT / "scripts/macos"
PATCH = MAC / "setup-host-compat.patch"
APPLY = MAC / "apply-setup-host-overlay.sh"
HOST = Path("host/psxrecomp_codegen_host.c")
PIN = "219a3627f817c5ad60b852d368c1bebc4f584b71"
BASELINE = "--baseline" in sys.argv
if BASELINE:
    sys.argv.remove("--baseline")

PROBE = r'''
#include "psxrecomp_codegen_host.c"

int main(int argc, char **argv) {
    static const PsxrecompCodegenHostConfig cfg = {
        .gen_marker_relpath = "generated/probe_dispatch.c",
        .build_dir_name = "build-release",
        .cmake_target = "probe-target",
        .exe_basename = "Product Probe",
    };
    g_cfg = &cfg;
    if (argc == 2 && strcmp(argv[1], "root") == 0) {
        char out[1024];
        if (!discover_project_root(out, sizeof(out)))
            return 2;
        puts(out);
        return 0;
    }
    if (argc >= 2 && strcmp(argv[1], "forward") == 0) {
        psxrecomp_codegen_host_forward_if_built(&cfg, argc, argv);
        puts("stayed in setup host");
        return 0;
    }
    if (argc == 3 && strcmp(argv[1], "health") == 0) {
        puts(toolchain_bin_is_healthy(argv[2]) ? "healthy" : "unhealthy");
        return 0;
    }
    return 64;
}
'''


def git(where, *args, check=True):
    return subprocess.run(["git", "-C", where, *args], check=check,
                          capture_output=True, timeout=30)


def staged_host(where):
    for name in (HOST, Path("host/psxrecomp_codegen_host.h")):
        target = where / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(git(PSX, "show", f"{PIN}:{name}").stdout)
    return where


def apply_overlay(where, check=True):
    return subprocess.run(["sh", APPLY, where], check=check, capture_output=True,
                          text=True, timeout=20)


def write(path, text="", executable=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if executable:
        path.chmod(0o755)


def project_markers(path):
    write(path / "game.toml")
    write(path / "psxrecomp/psxrecomp_cli.py")


@unittest.skipUnless(sys.platform == "darwin", "requires the native macOS host")
class HostBehavior(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(prefix="psx setup test ")
        cls.addClassCleanup(temp.cleanup)
        cls.scratch = Path(temp.name).resolve()
        # The metadata-free copy is deliberately *inside* another Git worktree.
        # A plain apply from the wrong Git root can silently skip all hunks here.
        git(cls.scratch, "init", "--quiet")
        staged = staged_host(cls.scratch / "staged sources/psxrecomp")
        if not BASELINE:
            result = apply_overlay(staged, check=False)
            if result.returncode:
                raise AssertionError(result.stderr)
        cls.compiled_host = cls.scratch / "setup probe"
        subprocess.run(["/usr/bin/clang", "-std=gnu11", "-I", staged / "host",
                        "-I", PROJECT / "recomp-ui/src", "-x", "c", "-",
                        "-Wl,-dead_strip", "-o", cls.compiled_host], input=PROBE, text=True,
                       check=True, timeout=60)

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="case ", dir=self.scratch)
        self.addCleanup(temp.cleanup)
        self.case = Path(temp.name)
        self.project = self.case / "Extracted Game"
        self.cwd = self.case / "Unrelated Folder"
        self.cwd.mkdir()
        self.exe = self.project / "Setup Host.app/Contents/MacOS/Setup Probe"
        self.exe.parent.mkdir(parents=True)
        shutil.copy2(self.compiled_host, self.exe)
        project_markers(self.project)
        self.pack = self.case / "Portable Toolchain/bin"
        self.pack.mkdir(parents=True)
        write(self.pack / "cmake", "#!/bin/sh\n[ \"$1\" = --version ]\n", True)
        self.env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(self.cwd)}
        if "DEVELOPER_DIR" in os.environ:
            self.env["DEVELOPER_DIR"] = os.environ["DEVELOPER_DIR"]

    def probe(self, *args, executable=None, cwd=None, **extra_env):
        return subprocess.run([executable or self.exe, *args], cwd=cwd or self.cwd,
                              env={**self.env, **extra_env}, capture_output=True,
                              text=True, timeout=15)

    def product_path(self):
        write(self.project / "generated/probe_dispatch.c")
        write(self.project / "psxrecomp/generated/OpenBIOS_dispatch.c")
        product = self.project / "build-release/Product Probe"
        product.parent.mkdir()
        return product

    def test_discovers_project_from_bundle_outside_project_cwd(self):
        result = self.probe("root")
        self.assertEqual((result.returncode, result.stdout.strip()),
                         (0, str(self.project)), result.stderr)

    def test_bundle_project_wins_over_unrelated_valid_cwd_and_symlink(self):
        project_markers(self.cwd)
        symlink = self.cwd / "Alias"
        symlink.symlink_to(self.exe)
        result = self.probe("root", executable=symlink)
        self.assertEqual((result.returncode, result.stdout.strip()),
                         (0, str(self.project)), result.stderr)

    def test_reopen_execs_product_and_preserves_arguments(self):
        product = self.product_path()
        write(product, "#!/bin/sh\nprintf '%s\\n' \"$PWD\" \"$@\"\n", True)
        # Start within the project to isolate self-path from root discovery.
        result = self.probe("forward", "argument with spaces", cwd=self.project)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         [str(self.project), "forward", "argument with spaces", "--launcher"])
        # Quiver/Finder need not use the extracted project as their working directory.
        result = self.probe("forward", "--launcher")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [str(self.project), "forward", "--launcher"])

    def test_does_not_exec_itself_through_product_symlink(self):
        self.product_path().symlink_to(self.exe)
        result = self.probe("forward", cwd=self.project)
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "stayed in setup host"))

    def test_official_layout_uses_system_clang_and_native_linker(self):
        result = self.probe("health", self.pack)
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "healthy"), result.stderr)
        literal = self.case / "Toolchain $fixture"
        self.pack.parent.rename(literal)
        result = self.probe("health", literal / "bin")
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "healthy"), result.stderr)

    def test_broken_system_compiler_is_not_accepted(self):
        invalid = str(self.case / "Missing Developer Directory")
        result = self.probe("health", self.pack, DEVELOPER_DIR=invalid)
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "unhealthy"), result.stderr)

    def test_partial_or_broken_bundled_compiler_is_not_hidden_by_system_clang(self):
        compiler = self.pack / "clang"
        linker = self.pack / "ld.lld"
        compiler.symlink_to(self.case / "missing compiler")
        result = self.probe("health", self.pack)
        self.assertEqual(result.stdout.strip(), "unhealthy", result.stderr)
        compiler.unlink()
        write(compiler, "#!/bin/sh\nexit 0\n", True)
        result = self.probe("health", self.pack)
        self.assertEqual(result.stdout.strip(), "unhealthy", result.stderr)
        write(linker, "#!/bin/sh\nexec /usr/bin/ld \"$@\"\n", True)
        # This compiler returns zero even for compilation but produces no binary.
        result = self.probe("health", self.pack)
        self.assertEqual(result.stdout.strip(), "unhealthy", result.stderr)
        compiler.unlink()
        compiler.symlink_to("/usr/bin/clang")
        result = self.probe("health", self.pack)
        self.assertEqual(result.stdout.strip(), "healthy", result.stderr)
        write(linker, "#!/bin/sh\nexit 42\n", True)
        result = self.probe("health", self.pack)
        self.assertEqual(result.stdout.strip(), "unhealthy", result.stderr)


@unittest.skipIf(BASELINE, "apply-entrypoint tests need the overlay")
class OverlayApplication(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="psx overlay test ")
        self.addCleanup(temp.cleanup)
        self.scratch = Path(temp.name).resolve()

    def test_plain_git_apply_and_refusal_to_reapply(self):
        source = staged_host(self.scratch / "plain source")
        original = (source / HOST).read_bytes()
        git(source, "apply", PATCH)
        applied = (source / HOST).read_bytes()
        self.assertNotEqual(original, applied)
        self.assertNotEqual(apply_overlay(source, check=False).returncode, 0)
        self.assertEqual((source / HOST).read_bytes(), applied)

    def test_refuses_modified_or_partially_applied_source(self):
        source = staged_host(self.scratch / "wrong source")
        preimage = (source / HOST).read_bytes()
        (source / HOST).write_bytes(b"/* unrelated change */\n" + preimage)
        self.assertNotEqual(apply_overlay(source, check=False).returncode, 0)
        self.assertEqual((source / HOST).read_bytes(), b"/* unrelated change */\n" + preimage)

        (source / HOST).write_bytes(preimage)
        subprocess.run(["git", "-C", source, "apply", "-"], check=True,
                       input=self.first_hunk(), timeout=20)
        partial = (source / HOST).read_bytes()
        self.assertNotEqual(partial, preimage)
        self.assertNotEqual(apply_overlay(source, check=False).returncode, 0)
        self.assertEqual((source / HOST).read_bytes(), partial)

    def test_refuses_a_truncated_but_applicable_patch(self):
        source = staged_host(self.scratch / "intact source")
        preimage = (source / HOST).read_bytes()
        scripts = self.scratch / "alternate scripts"
        scripts.mkdir()
        wrapper = shutil.copy2(APPLY, scripts / APPLY.name)
        patch = scripts / PATCH.name
        patch.write_bytes(self.first_hunk())
        git(source, "apply", "--check", patch)  # Valid diff, but incomplete.
        result = subprocess.run(["sh", wrapper, source], capture_output=True, timeout=20)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((source / HOST).read_bytes(), preimage)

    def first_hunk(self):
        hunks = PATCH.read_bytes().split(b"\n@@ ", 2)
        self.assertEqual(len(hunks), 3)
        return b"\n@@ ".join(hunks[:2]) + b"\n"

    def test_pinned_checkout_must_be_clean_and_keeps_index_unchanged(self):
        source = self.scratch / "checkout with spaces"
        git(self.scratch, "clone", "--quiet", "--shared", "--no-checkout", PSX, source)
        git(source, "checkout", "--quiet", "--detach", PIN)
        # Reject an unrelated untracked file rather than resetting the caller's checkout.
        unrelated = source / "keep me"
        write(unrelated, "locally important")
        self.assertNotEqual(apply_overlay(source, check=False).returncode, 0)
        self.assertEqual(unrelated.read_text(), "locally important")
        unrelated.unlink()
        result = apply_overlay(source, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(git(source, "status", "--porcelain").stdout.decode().splitlines(),
                         [f" M {HOST}"])
        self.assertEqual(git(source, "rev-parse", "HEAD").stdout.decode().strip(), PIN)


if __name__ == "__main__":
    unittest.main(verbosity=2)
