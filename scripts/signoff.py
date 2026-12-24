#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Require exactly one literal Signed-off-by matching Git's configured identity.

Exit status: 0 for a valid message, 1 for a refused message, 2 when undecidable.
Git parses trailers for both message files and introduced commits (merges included)
through interpret-trailers --parse --no-divider with configuration isolated from
system, global, repository and environment sources so trailer.<token>.key aliases
never rewrite keys. Introduced commit messages stream from one UTF-8 git log
process one bounded record at a time; each record is judged by the same isolated
parser as it arrives, and a refusal, an oversized record, malformed output or
the deadline kills and reaps the process. Introduced messages are read with a
control-character comment prefix that starts no message line. The commit-msg path
judges the message Git will store the same way: it applies Git's cleanup for
commit.cleanup (unset: strip with an editor, whitespace without; scissors cuts only
with an editor) with Git's effective comment prefix (the last core.commentChar, or
core.commentString on Git 2.45 and later, last set wins). A --cleanup option never
reaches the hook: with commit.cleanup set it judges that mode, with an editor and no
setting the default, and without either (GIT_EDITOR=:) a message passes only when
every cleanup mode stores it signed. A --cleanup overriding commit.cleanup is refused
by the pre-push check, which reads the stored message.
Commit-msg cannot distinguish a literal scissors line typed in the editor from a -v cut,
so if Git keeps the text below it, commit-msg or pre-push catches a sign-off failure.

Introduced commits are reachable from the pushed tip and absent from the branch
and tag tips the push destination advertises. The caller reads tips with one git
ls-remote call per destination URL (destination_tips: prompts disabled, allow-listed
output, MAX_TIPS refs) and passes one tip set per destination;
introduced commits union across the tip sets, so a commit counts as present only when
every destination advertises history containing it. The advertised
head limits only a destination advertising it, or the walk with no destination
listed; a listed destination without refs is a destination, never "none listed".
Remote-tracking refs never limit history. Tips and heads missing locally are ignored
and, on a Git honouring GIT_NO_LAZY_FETCH, not fetched; the pushed tip must be local.

Refusal repair text follows the refusal site (commit-msg vs pre-push) and whether a
rejected pushed commit is the checked-out tip of the pushed local ref.

In the path-on-stdin mode the reader accepts only the file Git names as its commit
message file or merge message file; any other path, a truncated prefix included,
is undecidable (message-path allow-list).

Under deadline_scope every call gets the time left on one total deadline
(SIGNOFF_DEADLINE seconds), capped by its per-call timeout, and nested scopes keep
the outer clock, start and limit; outside a scope each Git call has GIT_TIMEOUT alone.
"""

from __future__ import annotations

import argparse
import contextlib
import contextvars
import os
import re
import subprocess  # nosec B404 - fixed local Git argv, no shell, explicit timeouts.
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import IO

MAX_COMMITS = 1000
MAX_TRAILERS = 1000
MAX_MESSAGE_CHARS = 1024 * 1024
LOG_CHUNK = 64 * 1024
MAX_FIELD_BYTES = 4 * MAX_MESSAGE_CHARS
LOG_ARGS = (
    "log",
    "--no-walk=unsorted",
    "--no-show-signature",
    "--no-patch",
    "--no-notes",
    "--encoding=UTF-8",
    "-z",
    "--format=%H%x00%B",
    "--stdin",
)
MAX_STDIN_PATH_BYTES = 4096
MAX_REMOTES = 1000
MAX_TIPS = 10000
_TIP_LINE = re.compile(r"(?P<sha>[0-9a-f]{40}|[0-9a-f]{64})\trefs/(?:heads|tags)/[^\x00-\x20\x7f]+")
GIT_TIMEOUT = 10
SIGNOFF_DEADLINE = 120
SEPARATOR_PIN = ("trailer.separators=:",)
_COMMENT_PREFIX_CANDIDATES = ("\x01", "\x02", "\x03")
COMMENT_STRING_VERSION = (2, 45)
_GIT_VERSION = re.compile(r"git version (\d+)\.(\d+)")
CUT_LINE = "------------------------ >8 ------------------------\n"
# Cleanup Git runs per commit.cleanup value, without and with an editor (get_cleanup_mode).
_GIT_CLEANUP = {
    "default": ("space", "all"),
    "verbatim": ("none", "none"),
    "whitespace": ("space", "space"),
    "strip": ("all", "all"),
    "scissors": ("space", "space"),
}
IDENTITY_PIN = ("user.useConfigOnly=true",)
REASON_MISSING = "no Signed-off-by trailer"
REPAIR_COMMIT_MSG_MISSING = (
    "retry the refused git commit command with the sign-off option (git commit --signoff); "
    "an in-progress merge also concludes with git commit --signoff"
)
REPAIR_COMMIT_MSG_EDIT = (
    "edit the message so exactly one Signed-off-by trailer with the expected identity remains, "
    "then retry the refused git commit command"
)
REPAIR_MISSING = "amend with the sign-off option (git commit --amend --signoff)"
REPAIR_EDIT = (
    "amend the message (git commit --amend) so exactly one Signed-off-by trailer with the "
    "expected identity remains"
)
# The active total deadline of one sign-off check: (clock, start, limit), else None.
_DEADLINE: contextvars.ContextVar[tuple[Callable[[], float], float, float] | None] = (
    contextvars.ContextVar("signoff_deadline", default=None)
)


def seconds_left(
    clock: Callable[[], float], start: float, limit: float, label: str, *, zero_ok: bool = False
) -> float:
    """Return the seconds left of a deadline, raising once it has passed (or is just used up)."""
    left = limit - (clock() - start)
    if left < 0 or (left == 0 and not zero_ok):
        raise ValueError(f"{label} deadline of {limit} s passed")
    return left


@contextlib.contextmanager
def deadline_scope(
    limit: float = SIGNOFF_DEADLINE, clock: Callable[[], float] = time.monotonic
) -> Iterator[None]:
    """Run calls inside under one total deadline, keeping any outer active deadline."""
    if _DEADLINE.get() is not None:
        yield
        return
    token = _DEADLINE.set((clock, clock(), limit))
    try:
        yield
    finally:
        _DEADLINE.reset(token)


def call_timeout(cap: float = GIT_TIMEOUT) -> float:
    """Return cap, or the smaller time left on the active deadline, failing closed."""
    active = _DEADLINE.get()
    if active is None:
        return cap
    clock, start, limit = active
    return min(cap, seconds_left(clock, start, limit, "sign-off check"))


def _isolated_git_env() -> dict[str, str]:
    """Build an environment that hides system, global, repository and env Git config."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_DIR=os.path.join(os.devnull, "git"),
    )
    return env


def _run_git(
    args: list[str],
    text: str | None = None,
    cwd: str | None = None,
    *,
    missing_ok: bool = False,
    env: dict[str, str] | None = None,
) -> str:
    """Execute git --no-replace-objects with call_timeout and strict UTF-8 decoding."""
    subcommand = args[2] if len(args) > 2 and args[0] == "-c" else args[0]
    timeout = call_timeout()
    try:
        result = subprocess.run(  # nosec B603 B607 - fixed Git executable, argv data, no shell.
            ["git", "--no-replace-objects", *args],
            input=text if text is not None else "",
            cwd=cwd,
            env=env,
            capture_output=True,
            encoding="utf-8",
            check=False,
            timeout=timeout,
        )
    except (OSError, UnicodeError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"git {subcommand} failed: {type(exc).__name__}") from exc
    if result.returncode == 1 and missing_ok:
        return ""
    if result.returncode:
        raise ValueError(f"git {subcommand} exited {result.returncode}")
    return result.stdout


def git(
    args: list[str],
    text: str | None = None,
    cwd: str | None = None,
    *,
    missing_ok: bool = False,
    config: tuple[str, ...] = (),
) -> str:
    """Run local Git without replacement objects, with a deadline, failing closed on errors."""
    configured = [item for entry in config for item in ("-c", entry)]
    configured.extend(args)
    return _run_git(configured, text, cwd, missing_ok=missing_ok)


def identity(cwd: str | None = None) -> str:
    """Read the committer identity the sign-off option writes, never an autodetected one."""
    unset = "Git identity unset or empty (committer name and email required)"
    try:
        ident = git(["var", "GIT_COMMITTER_IDENT"], cwd=cwd, config=IDENTITY_PIN)
    except ValueError as exc:
        raise ValueError(f"{unset}: {exc}") from exc
    name_email = ident.removesuffix("\n").rsplit(" ", 2)[0]
    name, separator, rest = name_email.partition(" <")
    if not separator or not rest.endswith(">") or not name.strip() or not rest[:-1].strip():
        raise ValueError(unset)
    return name_email


def trailer_values(text: str) -> list[str]:
    """Extract Signed-off-by values from formatted trailer lines, empty values included."""
    lines = text.split("\n")
    if len(lines) > MAX_TRAILERS:
        raise ValueError(f"more than {MAX_TRAILERS} trailers")
    values = []
    for line in lines:
        key, separator, value = line.partition(":")
        if separator and key.casefold() == "signed-off-by":
            values.append(value.strip())
    return values


def git_version(cwd: str | None = None) -> tuple[int, int]:
    """Return the installed Git's major and minor version, failing closed on other output."""
    match = _GIT_VERSION.match(git(["version"], cwd=cwd))
    if match is None:
        raise ValueError("cannot read the Git version")
    return int(match[1]), int(match[2])


def effective_comment_prefix(cwd: str | None = None, *, auto: str | None = None) -> str | None:
    """Read the effective comment prefix from all Git configuration sources; auto maps to auto."""
    command = ["config", "-z", "--get-regexp", r"^core\.comment(char|string)$"]
    result = git(command, cwd=cwd, missing_ok=True)
    if not result:
        return None
    entries = [e for e in result.split("\0") if e]
    strings = [e for e in entries if e.split("\n", 1)[0] == "core.commentstring"]
    if strings and git_version(cwd) < COMMENT_STRING_VERSION:
        entries = [e for e in entries if e not in strings]
    if not entries:
        return None
    last = entries[-1]
    value = last.split("\n", 1)[1] if "\n" in last else ""
    if not value:
        return None
    if value.lower() == "auto":
        if auto is not None:
            return auto
        raise ValueError(
            "core.commentChar/core.commentString is set to 'auto'; "
            "the hook cannot see the editor buffer Git picks the prefix from; "
            "set an explicit core.commentChar or core.commentString"
        )
    return value


def _pick_comment_prefix(message: str) -> str:
    """Return a control-character prefix that starts no line of the message."""
    for candidate in _COMMENT_PREFIX_CANDIDATES:
        if not any(line.startswith(candidate) for line in message.splitlines()):
            return candidate
    raise ValueError("no safe comment prefix candidate found")


def message_values(
    message: str,
    cwd: str | None = None,
    comment_prefix: str | None = None,
) -> list[str]:
    """Extract literal Signed-off-by values through Git's config-isolated trailer parser."""
    command = ["-c", *SEPARATOR_PIN, "interpret-trailers", "--parse", "--no-divider"]
    if comment_prefix is not None:
        command = ["-c", f"core.commentChar={comment_prefix}", *command]
    return trailer_values(_run_git(command, message, cwd, env=_isolated_git_env()))


def configured_cleanup(cwd: str | None = None) -> str | None:
    """Return the last commit.cleanup value from all Git configuration sources, None when unset."""
    raw = git(["config", "--get", "commit.cleanup"], cwd=cwd, missing_ok=True)
    if not raw:
        return None
    value = raw.removesuffix("\n")
    if value not in _GIT_CLEANUP:
        raise ValueError(f"commit.cleanup is {value!r}, not a cleanup mode Git accepts")
    return value


def _cut_at_scissors(message: str, prefix: str) -> str:
    """Drop Git's scissors line and everything below it (wt_status_locate_end)."""
    line = f"{prefix} {CUT_LINE}"
    if message.startswith(line):
        return ""
    index = message.find(f"\n{line}")
    return message if index < 0 else message[: index + 1]


def _cleaned(message: str, cleanup: str, editor: bool, prefix: str) -> str:
    """Return the message Git stores after one cleanup (sequencer.c cleanup_message)."""
    # A literal scissors line looks like Git's -v cut. If Git keeps the text below,
    # commit-msg or pre-push catches a sign-off failure.
    if editor:
        message = _cut_at_scissors(message, prefix)
    if cleanup == "none":
        return message
    command = ["stripspace"]
    if cleanup == "all":
        command = ["-c", f"core.commentChar={prefix}", "stripspace", "--strip-comments"]
    return _run_git(command, message, env=_isolated_git_env())


def stored_messages(message: str, cwd: str | None = None) -> list[str]:
    """Return each distinct message Git may store from a commit-msg buffer."""
    editor = os.environ.get("GIT_EDITOR") != ":"
    setting = configured_cleanup(cwd)
    if setting is not None:
        settings: tuple[str, ...] = (setting,)
    elif editor:
        settings = ("default",)
    else:
        settings = tuple(_GIT_CLEANUP)
    # Without an editor, auto picks a character that starts no line, as the kept reading does.
    auto = None if editor else _pick_comment_prefix(message)
    prefix = effective_comment_prefix(cwd, auto=auto) or "#"
    cleanups = dict.fromkeys(_GIT_CLEANUP[name][int(editor)] for name in settings)
    return list(dict.fromkeys(_cleaned(message, item, editor, prefix) for item in cleanups))


def judge_stored(message: str, expected: str, cwd: str | None = None) -> str | None:
    """Judge each message Git may store as introduced messages are judged; first refusal wins."""
    for stored in stored_messages(message, cwd):
        prefix = _pick_comment_prefix(stored)
        reason = judge(message_values(stored, cwd, comment_prefix=prefix), expected)
        if reason:
            return reason
    return None


def _read_head(args: list[str], cwd: str | None) -> str | None:
    """Run one read of HEAD; None when it prints nothing or fails, deadline errors raised."""
    call_timeout()
    try:
        out = git(args, cwd=cwd, missing_ok=True).strip()
    except ValueError:
        call_timeout()
        return None
    return out or None


def checked_out_head(cwd: str | None = None) -> str | None:
    """Return the commit SHA of HEAD, or None when HEAD is unborn or unreadable."""
    return _read_head(["rev-parse", "--verify", "--quiet", "HEAD^{commit}"], cwd)


def checked_out_ref(cwd: str | None = None) -> str | None:
    """Return the full ref name of the checked-out branch, or None when detached or unreadable."""
    return _read_head(["symbolic-ref", "--quiet", "HEAD"], cwd)


def rejected_commit_sha(reason: str) -> str:
    """Extract the commit SHA prefix added by check_commits, if present."""
    prefix, separator, _ = reason.partition(": ")
    if separator and prefix.startswith("commit "):
        return prefix.removeprefix("commit ")
    return ""


def commit_parents(sha: str, cwd: str | None = None) -> tuple[str, ...]:
    """Return the parent SHAs of one commit in Git parent order, empty for a root."""
    output = git(
        ["log", "--format=%P", "-1", "--no-show-signature", "--end-of-options", sha],
        cwd=cwd,
    )
    return tuple(output.split())


def _non_tip_repair(sha: str, target: str, parents: Sequence[str] | None) -> str:
    """Build the repair text for a rejected commit that is not the checked-out tip."""
    if parents is None:
        return (
            f"commit {sha} is not the checked-out tip of the pushed history, so amend "
            f"does not reach it; rewrite it in the history of {target}, give it exactly "
            "one Signed-off-by trailer with the expected identity, then push again"
        )
    if len(parents) == 1:
        return (
            f"commit {sha} is not the checked-out tip of the pushed history, so amend "
            f"does not reach it; rewrite it in the history of {target} (for "
            "example an interactive rebase from its parent that stops at it), give it "
            "exactly one Signed-off-by trailer with the expected identity, then push "
            "again"
        )
    if not parents:
        return (
            f"commit {sha} is not the checked-out tip of the pushed history, so amend "
            f"does not reach it; rewrite it in the history of {target} (for example "
            "git rebase -i --root, mark that commit for reword or edit), give it "
            "exactly one Signed-off-by trailer with the expected identity, then push "
            "again"
        )
    return (
        f"commit {sha} is not the checked-out tip of the pushed history, so amend "
        f"does not reach it; rewrite it in the history of {target} (for example "
        f"git rebase -i --rebase-merges {parents[0]}, change that merge's "
        "merge -C todo line to merge -c so its message opens for editing; a plain "
        "interactive rebase drops merges), give it exactly one Signed-off-by trailer "
        "with the expected identity, then push again"
    )


def repair_text(
    reason: str,
    *,
    site: str = "pre-push",
    rewrite_target: str | None = None,
    head_sha: str | None = None,
    parents: Sequence[str] | None = None,
) -> str:
    """Choose the corrective instruction by refusal site and rejected commit position."""
    missing = REASON_MISSING in reason
    if site == "commit-msg":
        return REPAIR_COMMIT_MSG_MISSING if missing else REPAIR_COMMIT_MSG_EDIT
    sha = rejected_commit_sha(reason)
    if rewrite_target is not None and (not sha or sha != head_sha):
        return _non_tip_repair(sha, rewrite_target, parents)
    return REPAIR_MISSING if missing else REPAIR_EDIT


def judge(values: list[str], expected: str) -> str | None:
    """Accept exactly one trailer whose value equals the configured identity."""
    if not values:
        return REASON_MISSING
    if len(values) != 1:
        return "more than one Signed-off-by trailer"
    if values[0] != expected:
        return f"Signed-off-by has other identity; expected {expected}"
    return None


def destination_tips(url: str, cwd: str | None = None) -> tuple[str, ...]:
    """List branch and tag tips from the destination URL, refusing insteadOf rewrites."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    resolved = _run_git(
        ["ls-remote", "--get-url", "--end-of-options", url],
        cwd=cwd,
        env=env,
    ).rstrip("\n")
    if resolved != url:
        raise ValueError(
            "destination URL rewritten by insteadOf (URLs withheld: may hold credentials)"
        )
    # --heads: Git 2.32+ spelling; deprecated since 2.46, pinned by argv test.
    out = _run_git(
        ["ls-remote", "--heads", "--tags", "--end-of-options", url],
        cwd=cwd,
        env=env,
    )
    if out.endswith("\n"):
        out = out[:-1]
    lines = out.split("\n") if out else []
    if len(lines) > MAX_TIPS:
        raise ValueError(f"more than {MAX_TIPS} destination refs")
    tips: list[str] = []
    seen: set[str] = set()
    for line in lines:
        match = _TIP_LINE.fullmatch(line)
        if match is None:
            raise ValueError("unexpected ls-remote output line")
        sha = match["sha"]
        if sha not in seen:
            seen.add(sha)
            tips.append(sha)
    return tuple(tips)


def _without_shell_quotes(line: str) -> str:
    """Undo the shell quoting that newer Lefthook versions add to a path."""
    # A path from Git ends in the message file name, so a final quote is never its own.
    if line.startswith("'") and line.endswith("'"):
        return line[1:-1].replace("'\"'\"'", "'")
    return line


def read_message_path_stdin() -> str:
    """Read exactly one message-file path line from standard input with a byte cap."""
    data = sys.stdin.read(MAX_STDIN_PATH_BYTES + 1)
    if len(data) > MAX_STDIN_PATH_BYTES:
        raise ValueError(f"message path stdin exceeds {MAX_STDIN_PATH_BYTES} bytes")
    if not data.strip():
        raise ValueError("empty message path stdin")
    body = data.rstrip("\n")
    if "\n" in body:
        raise ValueError("message path stdin must be exactly one line")
    if not body:
        raise ValueError("empty message path stdin")
    return _without_shell_quotes(body)


def is_git_message_file(path: str) -> bool:
    """Tell whether the path names Git's own commit message file or merge message file."""
    for name in ("COMMIT_EDITMSG", "MERGE_MSG"):
        known = git(["rev-parse", "--git-path", name]).removesuffix("\n")
        try:
            if os.path.samefile(path, known):
                return True
        except OSError:
            continue
    return False


def _rev_list_introduced(
    local_sha: str,
    remote_sha: str,
    tips: Sequence[str],
    cwd: str | None,
) -> list[str]:
    """List commits reachable from local_sha but absent from the tips and advertised head."""
    # Git 2.45+ and the 2024-04 fixes 2.39.4, 2.40.2, 2.41.1, 2.42.2, 2.43.4, 2.44.1 honour
    # GIT_NO_LAZY_FETCH; other Git fetches anyway. An absent tip is ignored (over-includes, safe).
    no_fetch_env = {**os.environ, "GIT_NO_LAZY_FETCH": "1"}
    known = _run_git(
        ["rev-parse", "--verify", "--quiet", f"{local_sha}^{{commit}}"],
        None,
        cwd,
        missing_ok=True,
        env=no_fetch_env,
    ).strip()
    if not known:
        raise ValueError(f"pushed commit {local_sha} is not a local commit")
    lines = [local_sha, "--not", *tips]
    if set(remote_sha) != {"0"}:
        lines.append(remote_sha)
    commits = _run_git(
        ["rev-list", f"--max-count={MAX_COMMITS + 1}", "--ignore-missing", "--stdin"],
        "\n".join(lines) + "\n",
        cwd,
        env=no_fetch_env,
    ).splitlines()
    if len(commits) > MAX_COMMITS:
        raise ValueError(f"more than {MAX_COMMITS} introduced commits")
    return commits


def introduced_commits(
    local_sha: str,
    remote_sha: str,
    cwd: str | None = None,
    *,
    tip_sets: Sequence[Sequence[str]] = (),
) -> list[str]:
    """Union the commits each destination lacks, judged by its tips and the head it holds."""
    if len(tip_sets) > MAX_REMOTES:
        raise ValueError(f"more than {MAX_REMOTES} destinations")
    listed = bool(tip_sets)
    sets = tip_sets or ((),)
    union: list[str] = []
    seen: set[str] = set()
    for tips in sets:
        head = remote_sha if not listed or remote_sha in tips else "0" * 40
        introduced = _rev_list_introduced(local_sha, head, tips, cwd)
        for commit in introduced:
            if commit in seen:
                continue
            seen.add(commit)
            union.append(commit)
            if len(union) > MAX_COMMITS:
                raise ValueError(f"more than {MAX_COMMITS} introduced commits")
    return union


def _start_log(commits: Sequence[str], cwd: str | None) -> subprocess.Popen[bytes]:
    """Start a bounded git log process reading SHAs from a temporary file."""
    with tempfile.TemporaryFile() as tmp:
        tmp.write(("\n".join(commits) + "\n").encode("ascii"))
        tmp.seek(0)
        try:
            process = subprocess.Popen(  # nosec B603 B607 - fixed Git executable, argv data, no shell.
                ["git", "--no-replace-objects", *LOG_ARGS],
                stdin=tmp,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=cwd,
                env=None,
            )
        except OSError as exc:
            raise ValueError(f"git log failed: {type(exc).__name__}") from exc
    return process


def _log_fields(stream: IO[bytes], count: int) -> Iterator[bytes]:
    """Yield NUL-terminated fields from a byte stream, bounded by MAX_FIELD_BYTES."""
    total = count * 2
    buf = bytearray()
    yielded = 0
    for _ in range(count * (MAX_FIELD_BYTES + 1) * 2 + 2):
        chunk = stream.read1(LOG_CHUNK)
        if not chunk:
            break
        buf.extend(chunk)
        for _ in range(total - yielded):
            idx = buf.find(b"\0")
            if idx < 0:
                break
            field = bytes(buf[:idx])
            del buf[: idx + 1]
            yielded += 1
            yield field
        if yielded >= total:
            if buf or stream.read1(1):
                raise ValueError("cannot parse Git commit trailer records")
            return
        if len(buf) > MAX_FIELD_BYTES:
            raise ValueError(f"message exceeds {MAX_MESSAGE_CHARS} characters")


def _log_records(stream: IO[bytes], commits: Sequence[str]) -> Iterator[tuple[str, str]]:
    """Pair log fields into (sha, message) records with order and size checks."""
    fields = _log_fields(stream, len(commits))
    for index in range(len(commits)):
        try:
            sha = next(fields).decode("utf-8")
            message = next(fields).decode("utf-8")
        except StopIteration:
            raise ValueError("cannot parse Git commit trailer records") from None
        except UnicodeDecodeError as exc:
            raise ValueError("cannot decode Git commit record") from exc
        if sha != commits[index]:
            raise ValueError("Git returned unexpected commit order")
        if len(message) > MAX_MESSAGE_CHARS:
            raise ValueError(f"message exceeds {MAX_MESSAGE_CHARS} characters")
        yield (sha, message)
    if next(fields, None) is not None:
        raise ValueError("cannot parse Git commit trailer records")


def _finish_log(process: subprocess.Popen[bytes], completed: bool) -> None:
    """Kill or wait on the log process, reap it, and close its stdout pipe."""
    try:
        if not completed:
            process.kill()
        try:
            process.wait(timeout=GIT_TIMEOUT)
        except subprocess.TimeoutExpired:
            process.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(timeout=GIT_TIMEOUT)
            raise ValueError("git log did not exit") from None
        if completed and process.returncode:
            raise ValueError(f"git log exited {process.returncode}")
    finally:
        if process.stdout:
            process.stdout.close()


def check_commits(
    local_sha: str,
    remote_sha: str,
    cwd: str | None = None,
    *,
    tip_sets: Sequence[Sequence[str]] = (),
) -> str | None:
    """Return the first invalid introduced commit and reason using one streamed log process."""
    commits = introduced_commits(
        local_sha,
        remote_sha,
        cwd,
        tip_sets=tip_sets,
    )
    if not commits:
        return None
    expected = identity(cwd)
    deadline = call_timeout(SIGNOFF_DEADLINE)
    process = _start_log(commits, cwd)
    deadline_hit = threading.Event()

    def on_deadline() -> None:
        """Mark the deadline as passed and kill Git."""
        deadline_hit.set()
        process.kill()

    timer = threading.Timer(deadline, on_deadline)
    timer.daemon = True
    timer.start()
    completed = False
    try:
        for sha, message in _log_records(process.stdout, commits):
            prefix = _pick_comment_prefix(message)
            reason = judge(message_values(message, cwd, comment_prefix=prefix), expected)
            if reason:
                return f"commit {sha}: {reason}"
        completed = True
    except ValueError as exc:
        if deadline_hit.is_set():
            raise ValueError("sign-off check deadline passed while reading git log") from exc
        raise
    finally:
        timer.cancel()
        _finish_log(process, completed)
    return None


def read_message(args: argparse.Namespace) -> str:
    """Read the message file named by the option or, on stdin, by Git's own message path."""
    if args.message_path_stdin:
        path = read_message_path_stdin()
        if not is_git_message_file(path):
            raise ValueError(
                f"message path {path!r} is not Git's commit message file or merge message "
                "file (message-path allow-list)"
            )
    else:
        path = args.message_file
    with Path(path).open(encoding="utf-8") as handle:
        message = handle.read(MAX_MESSAGE_CHARS + 1)
    if len(message) > MAX_MESSAGE_CHARS:
        raise ValueError(f"message exceeds {MAX_MESSAGE_CHARS} characters")
    return message


def main(argv: list[str] | None = None) -> int:
    """Validate a commit-msg file and report a corrective command on refusal."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--message-file", type=Path)
    group.add_argument("--message-path-stdin", action="store_true")
    args = parser.parse_args(argv)
    try:
        message = read_message(args)
        reason = judge_stored(message, identity())
    except (OSError, UnicodeError, ValueError) as exc:
        print(f"signoff: cannot decide: {exc}; refusing (fail closed)", file=sys.stderr)
        return 2
    if reason:
        print(
            f"signoff: refusing: {reason}; {repair_text(reason, site='commit-msg')}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
