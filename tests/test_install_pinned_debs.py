# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Install pinned packages from a cache or planted mirrors without root or network."""

from __future__ import annotations

import hashlib
import os
import subprocess  # nosec B404 - synthetic tests only, bounded local runner.
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "install_pinned_debs.sh"
PINS = ROOT / ".github" / "spirv-tools.sha256"
POOL_PATH = "pool/universe/x/x/x_1_amd64.deb"
PAYLOAD = b"planted package"


class InstallPinnedDebsTest(unittest.TestCase):
    """Judge the installer by its status and by what it hands to dpkg."""

    def setUp(self) -> None:
        """Plant a sudo that records its arguments, a pin list, a cache and a mirror root."""
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.base = Path(holder.name)
        self.cache = self.base / "cache"
        self.calls = self.base / "calls"
        self.pins = self.base / "pins"
        self.pins.write_text(f"{hashlib.sha256(PAYLOAD).hexdigest()}  {POOL_PATH}\n", "utf-8")
        tools = self.base / "bin"
        tools.mkdir()
        sudo = tools / "sudo"
        sudo.write_text(f'#!/bin/sh\necho "$@" >> "{self.calls}"\n', "utf-8")
        sudo.chmod(0o755)

    def mirror(self, name: str, payload: bytes | None) -> str:
        """Create a file mirror that serves the payload, or nothing at all."""
        target = self.base / name / POOL_PATH
        target.parent.mkdir(parents=True)
        if payload is not None:
            target.write_bytes(payload)
        return f"file://{self.base / name}"

    def install(self, *mirrors: str) -> subprocess.CompletedProcess[str]:
        """Run the installer with only the planted mirrors."""
        environment = {
            **os.environ,
            "PATH": f"{self.base / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "DEB_MIRRORS": " ".join(mirrors),
        }
        return subprocess.run(  # nosec B603 B607 - repository script, planted arguments.
            ["bash", str(SCRIPT), str(self.pins), str(self.cache)],
            env=environment,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    def assert_installed(self) -> None:
        """Require one dpkg call with the cached package of the pinned content."""
        package = self.cache / "x_1_amd64.deb"
        self.assertEqual(package.read_bytes(), PAYLOAD)
        self.assertEqual(self.calls.read_text("utf-8"), f"dpkg --install {package}\n")

    def test_cached_package_needs_no_mirror(self) -> None:
        """A cache hit installs although no mirror answers."""
        self.cache.mkdir()
        (self.cache / "x_1_amd64.deb").write_bytes(PAYLOAD)
        got = self.install("file:///nonexistent")
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        self.assertIn("cached x_1_amd64.deb", got.stdout)
        self.assert_installed()

    def test_second_mirror_replaces_a_failing_one(self) -> None:
        """A mirror without the package is named and the next one delivers it."""
        got = self.install(self.mirror("first", None), self.mirror("second", PAYLOAD))
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        self.assertIn("::warning::x_1_amd64.deb: file://", got.stdout)
        self.assert_installed()

    def test_last_pin_without_newline_is_installed(self) -> None:
        """A list that lacks its final newline loses no package."""
        self.pins.write_text(self.pins.read_text("utf-8").rstrip("\n"), "utf-8")
        got = self.install(self.mirror("first", PAYLOAD))
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        self.assert_installed()

    def test_corrupt_cache_entry_is_downloaded_again(self) -> None:
        """A cached file with other content never reaches dpkg."""
        self.cache.mkdir()
        (self.cache / "x_1_amd64.deb").write_bytes(b"damaged")
        got = self.install(self.mirror("first", PAYLOAD))
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        self.assert_installed()

    def test_other_content_from_every_mirror_is_refused(self) -> None:
        """Content that misses its digest fails the step and installs nothing."""
        got = self.install(self.mirror("first", b"other"))
        self.assertEqual(got.returncode, 1)
        self.assertIn("::error::x_1_amd64.deb: no mirror delivered", got.stdout)
        self.assertFalse(self.calls.exists())
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_slow_mirrors_are_accepted_when_no_mirror_is_fast(self) -> None:
        """A download refused by the speed limit is repeated once without that limit."""
        curl = self.base / "bin" / "curl"
        curl.write_text(
            f'''#!/bin/sh
echo "$*" >> "{self.base / "curl-calls"}"
case "$*" in *--speed-limit*) exit 28 ;; esac
while [ "$1" != "--output" ]; do shift; done
printf "%s" "{PAYLOAD.decode()}" > "$2"
''',
            "utf-8",
        )
        curl.chmod(0o755)
        got = self.install("http://first.invalid", "http://second.invalid")
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        self.assertEqual(got.stdout.count("::warning::"), 2)
        calls = (self.base / "curl-calls").read_text("utf-8").splitlines()
        self.assertEqual(["--speed-limit" in call for call in calls], [True, True, False])
        self.assertTrue(all("--max-time" in call for call in calls), calls)
        self.assert_installed()

    def test_empty_pin_list_is_refused(self) -> None:
        """An empty list must not pass as an installed toolset."""
        self.pins.write_text("", "utf-8")
        got = self.install("file:///nonexistent")
        self.assertEqual(got.returncode, 1)
        self.assertIn("lists no package", got.stdout)

    def test_check_job_installs_the_pinned_spirv_tools(self) -> None:
        """The check job restores the cache by the pin list and runs no apt itself."""
        workflow = yaml.safe_load((ROOT / ".github/workflows/series.yml").read_text("utf-8"))
        steps = workflow["jobs"]["check"]["steps"]
        runs = "\n".join(step.get("run", "") for step in steps)
        self.assertNotIn("apt-get", runs)
        self.assertIn("scripts/install_pinned_debs.sh .github/spirv-tools.sha256", runs)
        caches = [step for step in steps if step.get("uses", "").startswith("actions/cache@")]
        self.assertEqual(len(caches), 1)
        self.assertIn("hashFiles('.github/spirv-tools.sha256')", caches[0]["with"]["key"])
        names = [line.rsplit("/", 1)[1] for line in PINS.read_text("utf-8").splitlines()]
        self.assertEqual(len(names), 2)
        self.assertTrue(names[0].startswith("spirv-tools_"), names)
        self.assertTrue(names[1].startswith("glslang-tools_"), names)
