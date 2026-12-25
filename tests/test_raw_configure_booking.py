# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Replay the one booking call the guard passes and the near misses it refuses."""

from __future__ import annotations

import contextlib
import io
import json
import os
import pwd
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import raw_configure_booking
from tests.raw_configure_support import CLIENTS, GUARD_MOD, RawConfigureGuardBase

WORDS = "vidiko/ffmpeg-patches 481 fdf87244722fef767e3a676db9ac841e36caa20d /e/stand-in.md ae21"


class BookingCallTest(RawConfigureGuardBase):
    """Judge booking calls in process, with the script placed below a temporary home."""

    def setUp(self) -> None:
        """Place a script the guard refuses when it reads it, and use a clean environment."""
        super().setUp()
        self.home = self.root.resolve() / "home"
        self.script = self.home / raw_configure_booking.SCRIPT_BELOW_HOME
        self.script.parent.mkdir(parents=True)
        self.script.write_text(f'"{self.tree}/configure" --x\n', encoding="utf-8")
        self.call = f"bash {self.script} --stand-in {WORDS}"
        account = patch.object(
            raw_configure_booking.pwd, "getpwuid", return_value=SimpleNamespace(pw_dir=self.home)
        )
        account.start()
        self.addCleanup(account.stop)
        clean = patch.dict(os.environ, {"PATH": os.defpath}, clear=True)
        clean.start()
        self.addCleanup(clean.stop)

    def judge(self, command: str, client: str = "claude") -> int:
        """Return the exit status of the guard entry point for one command."""
        text = json.dumps(self.payload(client, command, self.root))
        stdin = SimpleNamespace(buffer=io.BytesIO(text.encode()))
        with (
            patch.object(GUARD_MOD.sys, "stdin", stdin),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            return GUARD_MOD.main(["--client", client])

    def refuse(self, *commands: str) -> None:
        """Assert that the guard refuses every command."""
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.judge(command), 2)

    def test_the_exact_call_passes_for_every_client(self) -> None:
        """The literal call passes although the script body alone is refused."""
        for client in CLIENTS:
            with self.subTest(client=client):
                self.assertEqual(self.judge(self.call, client), 0)
        self.refuse(f"bash {self.script}")

    def test_other_modes_are_refused(self) -> None:
        """A missing, different or extended mode word is read as any other script call."""
        for mode in ("", "--stand-in-clean", "--stand-in-scratch", "--replace", "--stand-in=1"):
            self.refuse(self.call.replace("--stand-in ", f"{mode} "))
        self.refuse(self.call.replace(" --stand-in", ""), f"{self.call} --stand-in")

    def test_only_five_plain_words_pass(self) -> None:
        """Four or six words, options, quotes, expansions, globs and redirections are refused."""
        head = self.call.removesuffix(" ae21")
        self.refuse(head, f"{self.call} extra", f"{head} ", f"{self.call} ")
        for word in ("-x", "'ae21'", '"ae21"', "$ID", "$(id)", "`id`", "a*", "{a,b}", "~", "a\\"):
            self.refuse(f"{head} {word}")
        for word in (">out", "<in", "a=b", "#x", "\u00e4", "a?", "[a]", "!!"):
            self.refuse(f"{head} {word}")
        for inside in (
            "'",
            '"',
            "$",
            "$(id)",
            "`id`",
            "\\",
            "*",
            "=",
            "~",
            *"{}[]#!:,",
            ";",
            "&",
            "|",
            "<",
            ">",
            "(",
            ")",
        ):
            self.refuse(f"{head} a{inside}b", f"{head} a{inside}")
        self.refuse(f"{head}  ae21", f"{head}\tae21")

    def test_a_second_command_is_refused(self) -> None:
        """Nothing may stand before or after the call, on the same line or another."""
        for tail in ("; id", " && id", " | cat", " &", "\nid", "\n", "\r"):
            self.refuse(f"{self.call}{tail}")
        for lead in ("id; ", "id\n", " ", "\n", "(", "{ ", "! "):
            self.refuse(f"{lead}{self.call}")

    def test_prefixes_and_other_starters_are_refused(self) -> None:
        """An assignment, a wrapper, a shell option or another shell is refused."""
        for lead in ("A=1 ", "PATH=/x ", "env ", "env -i ", "exec ", "command ", "timeout 5 "):
            self.refuse(f"{lead}{self.call}")
        for shell in ("sh", "/bin/bash", "bash -x", "bash --", "'bash'", ""):
            self.refuse(self.call.replace("bash ", f"{shell} ", 1))

    def test_other_spellings_of_the_path_are_refused(self) -> None:
        """A copy, a quoted path, a dot segment or a relative path is not the call."""
        copy = self.root / "agy-outcome.sh"
        copy.write_bytes(self.script.read_bytes())
        longer = self.script.with_name(f"{self.script.name}x")
        longer.write_bytes(self.script.read_bytes())
        same_length = self.script.with_name("agy-outcomx.sh")
        same_length.write_bytes(self.script.read_bytes())
        dotted = f"{self.script.parent}/../lanes/{self.script.name}"
        for path in (copy, f"'{self.script}'", dotted, longer, same_length, "~/x.sh"):
            self.refuse(self.call.replace(str(self.script), str(path)))

    def test_the_script_must_be_a_file_at_its_own_place(self) -> None:
        """A linked file or folder is refused, and a missing file or a folder is no call."""
        other = self.root / "other.sh"
        self.script.rename(other)
        self.assertFalse(raw_configure_booking.is_booking_call(self.call))
        self.script.symlink_to(other)
        self.refuse(self.call)
        self.script.unlink()
        self.script.mkdir()
        self.assertFalse(raw_configure_booking.is_booking_call(self.call))
        self.script.rmdir()
        other.rename(self.script)
        self.assertEqual(self.judge(self.call), 0)
        lanes = self.script.parent
        lanes.rename(self.root / "lanes")
        lanes.symlink_to(self.root / "lanes")
        self.refuse(self.call)

    def test_an_inherited_startup_environment_is_refused(self) -> None:
        """A startup file, a shell option or an exported function in the environment is refused."""
        for name in ("BASH_ENV", "ENV", "SHELLOPTS", "BASHOPTS", "BASH_FUNC_id%%"):
            with patch.dict(os.environ, {name: "x"}):
                self.refuse(self.call)

    def test_home_in_the_environment_does_not_move_the_script(self) -> None:
        """The account database names the home, so a planted HOME changes nothing."""
        with patch.dict(os.environ, {"HOME": str(self.root)}):
            self.assertEqual(raw_configure_booking.booking_script(), self.script)

    def test_a_home_with_shell_characters_is_no_call(self) -> None:
        """A blank or shell character in the home would make bash run another file."""
        for name in ("sp ace", "a;b", "a$b", "a'b", "a*b"):
            home = self.root.resolve() / name
            script = home / raw_configure_booking.SCRIPT_BELOW_HOME
            script.parent.mkdir(parents=True)
            script.write_text("echo ok\n", encoding="utf-8")
            account = SimpleNamespace(pw_dir=home)
            with (
                self.subTest(home=name),
                patch.object(raw_configure_booking.pwd, "getpwuid", return_value=account),
            ):
                call = f"bash {script} --stand-in {WORDS}"
                self.assertFalse(raw_configure_booking.is_booking_call(call))

    def test_the_script_name_is_the_decided_one(self) -> None:
        """The path below the home is written out, so another script name fails here."""
        self.assertEqual(
            raw_configure_booking.SCRIPT_BELOW_HOME,
            "dev/lusoris/praetor/tools/lanes/agy-outcome.sh",
        )

    def test_a_stalled_lookup_is_refused_at_the_deadline(self) -> None:
        """The booking check runs inside the guard deadline, so a stalled one refuses."""
        release = threading.Event()
        threads = []
        self.addCleanup(release.set)

        def stall(command: str) -> bool:
            """Wait until the test ends, but never hold up the main thread."""
            threads.append(threading.current_thread())
            if threads[-1] is not threading.main_thread():
                release.wait(30)
            return False

        with (
            patch.object(GUARD_MOD, "is_booking_call", side_effect=stall),
            patch.object(GUARD_MOD, "DEADLINE_SECONDS", 0.2),
            patch.object(GUARD_MOD.os, "_exit", side_effect=sys.exit),
            self.assertRaises(SystemExit) as caught,
        ):
            self.judge("echo ok")
        self.assertEqual(caught.exception.args, (2,))
        self.assertNotIn(threading.main_thread(), threads)

    def test_no_account_means_no_call(self) -> None:
        """Without an account database or an entry in it the call is read as any other."""
        with patch.object(raw_configure_booking, "pwd", None):
            self.refuse(self.call)
            self.assertEqual(self.judge("echo ok"), 0)
        with patch.object(pwd, "getpwuid", side_effect=KeyError("uid")):
            self.refuse(self.call)
            self.assertEqual(self.judge("echo ok"), 0)

    def test_the_real_home_is_used(self) -> None:
        """Without a stand-in account the path starts at the home of this user."""
        patch.stopall()
        home = Path(pwd.getpwuid(os.getuid()).pw_dir)
        self.assertEqual(
            raw_configure_booking.booking_script(), home / raw_configure_booking.SCRIPT_BELOW_HOME
        )
