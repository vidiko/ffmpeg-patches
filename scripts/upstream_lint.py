#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Check an upstream-bound FFmpeg branch before posting it.

Use the pre-commit configuration, commit-message checker and patcheck from
--base, never a branch's replacement. Every step reports its own return code;
patcheck's added-line hints fail only for the documented category allow-list,
even when its process exits zero. Other added-line hints, including unknown
categories, are reported for review. Hook edits fail inside a disposable worktree; dirty trees
are refused. --head must be checked out and --base must be its ancestor.

The added C/header line rules implement developer.texi, "Code formatting
conventions": no TAB characters, no trailing whitespace, and K&R braces.
Brace detection deliberately covers only single-line function declarations and
single-line control headers followed by a standalone brace. Comments, literals,
preprocessor directives, multiline signatures and ambiguous constructs are not
interpreted as declarations. Untouched whitespace violations in changed C/header
files are listed as pre-existing, without failing. An `else /* if (x) */` comment
that names a condition an earlier braced branch of the same chain already took is
judged the same way. This is a mechanical subset,
not a replacement for upstream review or the remaining developer.texi rules.

The fate-deps step checks lavfi video FATE registrations for LAVFI_INDEV and
WRAPPED_AVFRAME_DECODER: lavfi emits wrapped_avframe video packets, so an encoder
alone cannot satisfy decoding. Templates are reported without expansion,
macro argument transforms such as `$(2:%=%_DECODER)` are not expanded,
multi-file variables are reported unresolved, and audio PCM decoders are not checked.

The fate-refs step fails when a commit adds or empties a tests/ref/fate file whose CMD can
exit 0 after an error (ffprobe, or ffmpeg to the null muxer). It reads one literal
`fate-x: CMD = text` line and never expands a variable; it accepts a test program run by
path with plain arguments, and one command ending in `; test $$? -eq N` (N not 0) or `-ne 0`
whose first word is a function tests/fate-run.sh defines at the head, or a program path (no
`!`, grouping or shell builtin such as exec or exit; without fate-run.sh only paths). Any
other line that can set CMD or a harness variable, or a test with no literal CMD line, is
reported. A mode change of an already empty reference is skipped.

The fate-drop step fails when a commit adds or changes references of tests whose CMD sets
discard or drop on (1, true, y, yes, enable, enabled or on), and none of them keeps a frame
after a dropped one (first pts above 0, or a pts gap): a filter that ends the stream at its
first drop would pass them. It reads ffprobe pts= records and framecrc stream 0 records. Make
variables and $(call) macros below tests/ are expanded; one that can hide a drop option and
has no single plain value is an error (rc 2). Tests without a literal `fate-x: CMD = text`
line are not judged.

The regression-test step fails when a commit whose subject or body, outside its
Signed-off-by lines, says fix, fixes or fixed or names a defect (bug,
regression, misalignment, crash, overflow, overread, leak, wrong, incorrect,
broken, truncation, past the end, out of bounds, uninitialised, uninitialized,
use after free, double free, null dereference, null pointer dereference,
division by zero, divide by zero, undefined behaviour, undefined behavior,
deadlock, segfault, segmentation fault, memory corruption, heap corruption,
stack corruption, OOB, also when a line break splits the phrase) changes C,
header or assembly sources under lib*/ or fftools/ and no path
under a tests directory changes anywhere in base..head. --no-test-reason TEXT
waives it and prints the reason; when test paths do change, each fix commit must
be reached by name: a changed test path or one of its added lines must contain,
as a whole word, the stem of a source file the commit changes (a vf_, af_,
vsrc_, asrc_, avf_, avsrc_, vsink_, asink_ or f_ prefix also stripped) or a
function name Git prints in one of its source hunk headers. Quoted,
tab-terminated and binary test paths count, and the range diff forces the a/
and b/ prefixes whatever diff.noprefix says. The same waiver covers a fix the
changed tests do not name. A test that names the code without running the fixed
path is not detected.

The revert-proof step requires one measured scripts/revert_proof.py JSON record
(--revert-proof FILE, repeatable) per source fix commit in base..head.
Root commits imported through unrelated history are included against the empty
tree; fix wording and source-path classification apply as for other commits.
Stored parent headers are compared with Git's visible parents before classification.
The regression-test step classifies each fix commit's changed paths against its stored
parent when that parent object is available. A shallow clone that lacks the parent
object fails because those paths cannot be classified; fetch the parent with
``git fetch --deepen=<commits>`` or ``git fetch --unshallow`` so the step can classify
the commit. Shallow, grafted or replaced ancestry that hides parents gets an
incomplete-history finding instead of a snapshot diff; fetch missing history or restore
the original ancestry. A genuine zero-parent root keeps the empty-tree comparison.
The shared runner keeps successful Git stdout separate from stderr so advice
cannot become parsed data; failed and timed-out calls retain stderr diagnostics.
scripts/revert_proof.py runs the same trusted test command at HEAD and after
reversing source paths in a separate clean detached scratch checkout; the module
itself never writes to the caller work tree or index, but the command runs with the rights of the
user and can reach the caller by absolute path or through the shared Git directory.
Afterwards it detects only a moved head commit of the recorded ref or current HEAD;
a record binds content (commit and tree), not provenance.
Commands needing caller-only ignored or untracked inputs fail at HEAD (exit 3),
tracked changes that Git status shows are refused, and PWD names scratch.
Cleanup is attempted after every outcome the module survives, with failed removal
giving exit 5 and its path; input errors give exit 2, HEAD failure or movement
gives exit 3 without a record, and reverse-apply failure gives exit 4.
A command launch failure on either run gives exit 3 without a record; a started
process keeps its numeric exit code, including 127. The reader rejects timeout
and launch-error sentinels as no-verdict results.
An older record is removed before commands start; the tree argument must name the
root, and output must be outside that root and Git administration.
The record contains lowercase 40- or 64-hex commit, head, head_tree,
command, rc_head, rc_reverted and reverted_paths. The step checks that each
fix commit has a valid record whose head_tree matches head, whose rc_head is 0
and whose rc_reverted is a nonzero integer. The head must resolve to a commit
with head_tree, and reverted_paths must equal the sorted source paths of the fix.
Non-UTF-8 filenames round-trip through filesystem surrogate escapes, stored as
JSON escapes in UTF-8 records and restored unchanged by the reader.
Human output renders lone surrogates as visible backslash-u escapes without
changing Git arguments, stdin or stored records; literal escape spellings can
look identical, so distinguish them using stored JSON or raw Git path bytes.
Terminal findings, diagnostics and parser messages escape characters outside the
destination stream's encoding as visible backslash escapes. Emission failures
retain the caller's decided status, even when a stream is closed or broken.
At executable exit, a failed original stdout or stderr flush removes that stream
from interpreter cleanup; replacement streams remain owned by their callers.
Parser help, usage and errors always use plain text with colour detection disabled.
Help wrapping may still query the original standard output's terminal size.
Optional human reports use UTF-8, retaining valid Unicode and escaping lone
surrogates; terminal codec fallback does not alter the report file or JSON records.
End-to-end filename support is claimed only for UTF-8 filesystem encodings;
other filesystem encodings retain native decode/encode behavior but are unverified.
Base configuration and script files are extracted as their original blob bytes.
Raw commit and path lists above MAX_PATHS fail before classification; neither
list is silently truncated. Command environments have a separate
MAX_ENV_ENTRIES bound of 16384, leaving ample room for environments with
hundreds of entries without coupling them to path or commit scans. JSON object
keys and recorded command arguments have independent MAX_JSON_KEYS and
MAX_COMMAND_ARGS bounds of 2000 each. The producer refuses commands above the
shared argument cap before scratch work. Only the executable must be nonempty;
empty later string arguments remain valid. One valid record for a commit
satisfies the step; records that are schema-valid but stale or passing without
the fix are ignored when a valid one exists, while malformed ones remain
findings. A merge commit that carries fix wording cannot be proven by a revert
and is refused unless put in its own commit or waived, and more fix commits
than MAX_CLAIM_COMMITS is a finding of the step. --no-revert-proof-reason TEXT
waives the step and lists the waived commits.

The diagnostic-citation step fails a commit whose message names a compiler
diagnostic flag (-W...) together with workaround wording (workaround, false
positive, silence, suppress, spurious) unless the message carries a GCC
Bugzilla, LLVM bug, llvm-project issue or Compiler Explorer URL, or a line
starting `Reproducer:`; diagnostics named without a flag and workarounds
described in other words are not detected. The two-word phrases match across a
line break, and a flag suffix may contain `#`, uppercase letters, digits, `+`,
`_`, `=` and `-`.

The claim-scope step fails a commit whose message makes a blanket verification
claim (passes all tests, all or every test passes, fully or thoroughly tested
or verified, no regressions or no performance regressions, completely or 100%
safe, verified or tested), never waivable; a claim directly after not, never,
cannot, without or an n't contraction, and a safe claim followed by because or
since, are not claims. It also fails, never waivable, a commit whose message
claims faster encoding, decoding or transcoding (encoding is faster, faster
decoding, an encoder speedup, speeds up the encoder, an end-to-end speedup,
performance or throughput) without an end-to-end figure anywhere in the
message: an fps or frames/s number, ffmpeg -benchmark, a bench: utime= line,
speed= followed by a number, or hyperfine. A benchmark of one helper does not
show that; a claim after not, never, cannot, without, no or an n't contraction
earlier in its sentence (a decimal point inside a number is not a sentence end)
is no claim, and speed words other than these, such as time or a bare encoding
speed, are not detected. It also fails a commit whose message claims several
sites (both or all followed within two words, line breaks included, by loops,
callers, call sites, branches, paths, cases, functions, uses, instances,
places, sites or occurrences; every or each followed the same way by the
singular or plural of those nouns) while its diff changes exactly one hunk in
library or fftools sources; renamed files are diffed as renames, a deleted
source file counts its hunks, and one contiguous hunk counts as one site even
when it edits two adjacent branches or states an invariant of all callers;
--claim-reason TEXT waives only that several-sites rule. Signed-off-by lines in
any letter case are ignored, and a range of more than MAX_CLAIM_COMMITS commits
fails with rc 2; claims worded otherwise, and claims that a multi-hunk diff
still does not support, are not detected.

The step also fails, never waivable, a commit whose subject line claims error
handling. The summary is the text after every leading "<token>: " prefix whose
token holds no whitespace, or the whole subject when none is present. Each
clause of the summary ends at a comma, a semicolon, or the whitespace-bounded
word "and" between words. Within a clause, a verb counts only as the clause's
first word, so any word before it in that clause (including a negation such as
"do not" or "never") makes no claim there without suppressing later clauses. A
clause claims error handling when its first word is propagate, return, check,
handle, report, forward or catch in any inflection followed in the same clause
by error or failure (singular or plural) where singular error is not followed by
resilience, concealment, or singular or plural callback, string, message, text,
log, name or table; or when its first word is add, fix, improve, rework or
complete in any inflection followed in the same clause by error or failure
directly before handling, propagation, check, checks, checking or reporting. A
clause whose text after the verb holds no error, no errors, no failure, no
failures, instead of, unchanged or no more than makes no claim. An error noun in
a skipped prefix neither makes nor blocks a claim. The commit passes only when
its body, after dropping quoted hunk blocks (every line from a line starting
with "diff --git " or "@@ ", that start line included, up to the next empty
line), lines starting with ">", "<Token>-by:" trailer lines, and "<Token>:
<email or url>" trailer lines while keeping "- " and "+ " lines outside hunk
blocks, holds a sentence that names both a scope noun (singular or plural
error, failure, path, case or site, or behavior, behaviour or handling) and an
exclusion: remain or remains outside, stay or stays outside, outside this or
the change, outside this commit or series, out of scope, left for or to a
follow-up, not covered or handled by this change, remain, remains, stay or
stays unhandled, unchecked, ignored or unchanged, no other followed within
three words by error, errors, failure or failures and later in the same
sentence by remain, remains or is left, or is unchanged, are unchanged, as on
master or as before when the same sentence also holds other, remaining, rest or
existing, or one of the ERROR_SCOPE_BEHAVIOUR_NOUNS nouns (behavior, behaviour,
path, paths, case, cases, site, sites). Sentences split on ";", "?", "!" or "." at the
end of the body or before whitespace, not on ":", and a period inside a number,
inside an identifier such as pkg.dash_free(), or before whitespace after e.g,
i.e, cf, vs or etc does not end a sentence. --claim-reason TEXT does not waive
this rule. Error-handling subjects worded otherwise are not detected.

The doc-terms step fails when base..head adds lines both to library or fftools
sources and to Texinfo files under doc/, and an added source line shows a
behaviour whose added description leaves one of its cases out. The non-RGB
pair fires when the code tests non-RGB input (a comparison against a COLOR_RGB
constant, or a negated AV_PIX_FMT_FLAG_RGB flag test, in either operand order)
while the added docs say YUV but never non-RGB, gray or grey. The
unspecified-range pair fires on a colour range comparison while the added docs
mention range or rangein but never unspecified, unknown or untagged. The added
source lines are read from the head file with comments, string literals and
preprocessor lines blanked, so a comment that names the behaviour does not
count, and neither does a macro that tests the flag. It also fails when an added
line tests one AVOption field within three head lines of a test of a neighbour
field from the same AVOption table in that file, and the changed Texinfo entry
for that option gains text but never names any public option name that shares
the neighbour field (underscore in the name may match a hyphen or space).
Commented-out AVOption table headers and entry rows are ignored, whitespace
after -> is allowed in option tests, and naming any alias of the neighbour
field in a table that holds both options on different fields satisfies the entry.
Texinfo @c and @comment text and @ignore text in an entry do not name a neighbour option;
@verbatim and @verb text is literal, so a @c line inside it does name one.
An explicit array bound in an AVOption table header still starts a new table.
A structure field on the left of an assignment, in or outside a condition, is not a test,
even when the assignment operator sits on a later line, while a field read inside the
subscript of an assignment target is still a test.
Consecutive @item and @itemx headings share one entry, running to the line before the next
heading of the same table or that table's @end with inner blocks and raw blocks included;
the full entry text at head is used, not added lines alone. Only structure member access
with -> is treated as an option test, and inside an if or while condition only
the condition text counts, so a field assigned after the condition closes is not
an option test; interplay beyond the window of three head lines or across files
is not detected. --doc-reason TEXT waives it and prints the reason.
The non-RGB pair, the unspecified-range pair, and this option-interplay check
are the only doc-term rules; any other gap between what the code does and what
the docs say is not detected.

The doc-wrap step fails an added line of filled prose in a changed doc/*.texi
file that is shorter than half of both neighbouring prose lines, each at least
WRAP_MIN_NEIGHBOUR characters, does not end with a sentence mark or @*, and
leaves room on it for the first word of the next line (a leading inline
command counts up to its closing brace). Prose is a non-blank line outside
every block except the filled ones in TEXI_FILLED that starts with text or with
a TEXI_INLINE command and its brace; block names come from the file's own @end
lines read outside raw blocks, so lines in an unlisted block are never checked.
The raw blocks in TEXI_RAW (@verbatim, @ignore, @macro, @rmacro, @linemacro)
always open, and inside one only a nested opener that texi2any counts there and
an @end naming the innermost raw block change the open blocks, so an @end line
shown inside a raw block closes no outer block. --doc-reason TEXT waives it and
prints the reason.

The doc-reference step fails an added @ref, @xref or @pxref inside a @section
that follows wording such as described for or in, or same format as, in the
same sentence across the previous line, when its anchor sits in another
@section of the same file and the anchored table item names a library of that
section (a word of its title, or the part before its first -, whose lower-case
form is a name in configure's library lists at the checked head) that the
citing section does not name. References to nodes or to other files, and
deferrals worded otherwise, are not detected. --doc-reason TEXT waives it and
prints the reason. A listed name that is also an ordinary word (metal) counts
as a library; an unlisted name (QSV) does not.

The test-program step fails when base..head adds a C file directly under a
lib*/tests/ directory and a TESTPROGS assignment (TESTPROGS =, := or +=, or
TESTPROGS-$(CONFIG_X) +=) in that library's Makefile at head lists the file's
stem as a word, which registers a new TESTPROGS program. Continuation
lines are joined and make comments dropped first, so an OBJS entry or a
comment that names the stem does not count. Upstream reviewers ask for the
standard FATE structure instead: an input sample run through ffmpeg or
ffprobe and compared against a tests/ref reference. --test-program-reason TEXT
waives it and prints the reason. A program registered in another file or
through another variable, and a FATE test whose input another custom tool
builds, are not detected.

The c-rules step runs scripts/semgrep_scan.sh with .semgrep-ffmpeg.yml from
this repository over added, modified or renamed library, fftools and checkasm C and
header sources in base..head, reading a blanked scratch copy, and skips the run
when none changed. Object-like attribute macros discovered in libavutil/attributes.h
and standalone file-scope invocations of locally defined function-like macros
are replaced with spaces, preserving byte offsets and newlines. Preprocessor
directive lines remain unchanged; a missing attributes header is reported.
Results are read through an
allow-list: exit status 0 or 1, no semgrep_scan: warning line, and a JSON
output object whose paths.scanned list contains every requested path, whose
results name requested paths with non-empty rule ids, and whose errors list
holds only PartialParsing errors or validated Syntax error entries for requested
files. Matches whose line range
meets a file's rename-aware added lines or deletion positions fail with rc 1.
So do untouched matches that a second scan, of the base version of those files,
does not show: the range made an old line match. A failed base scan gives rc 2.
Matches the base already had and PartialParsing errors are reported without failing,
and any other status, warning, error shape or JSON failure gives rc 2.
A Syntax error for a requested file means the rules could not read it: rc 1
names the file and requires a check by hand of its touched lines.
--c-rule-reason TEXT waives findings only, never unread files or rc 2.
--c-rule-unread-waiver JSON is repeatable, one exact path per dated exception;
fields: path, rule=c-rules-unread, reason, category, entered (YYYY-MM-DD),
and expires (required for A, optional for B/C/D). B/C/D expire after 3/10/120
days; A requires 1-90 days. Expiry day is live; unused waivers fail.

The docstrings step checks diff-scoped doc-comment coverage across base..head
in --tree by running the pinned Praetor engine via .config/lefthook/engine.sh
docstrings check from this repository's root directory, where engine.sh reads
the workflow pin. Results pass through an allow-list: only exit 0 or 1 whose
first output line has the exact `Docstring coverage: ...% (... covered,
counted: ..., covered: ..., threshold: ...%)` form counts as a measured pass
(rc 0) or finding (rc 1); any other exit status or output, including a timeout
or an engine.sh refusal, fails with rc 2. --docstring-reason TEXT waives a
finding and prints the reason, and never waives an rc 2 result.
"""

from __future__ import annotations

import argparse
import functools
import inspect
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess  # nosec B404 - explicit argv, process-group cleanup, bounded deadlines.
import sys
import tempfile
import time
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, timedelta
from itertools import islice
from pathlib import Path, PurePosixPath

# Ensure repository root is on sys.path for test/tool imports
if str(Path(__file__).resolve().parent.parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import series
from scripts.process_group import kill_process_group  # noqa: E402
from scripts.upstream_lint_else import repeated_conditions  # noqa: E402
from scripts.upstream_lint_fate_drop import drop_tests as _fate_drop_tests  # noqa: E402
from scripts.upstream_lint_fate_drop import findings as _fate_drop_findings  # noqa: E402
from scripts.upstream_lint_fate_refs import fate_functions as _fate_functions  # noqa: E402
from scripts.upstream_lint_fate_refs import findings as _fate_ref_findings  # noqa: E402
from scripts.upstream_lint_fate_refs import read_files as _fate_read_files  # noqa: E402
from scripts.upstream_lint_fate_vars import commands as _fate_expanded_commands  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
_PROCESS_STREAMS = (("stdout", sys.__stdout__), ("stderr", sys.__stderr__))

PRE_COMMIT = "pre-commit"
ALLOWED_EXECUTABLES = frozenset({"git", "pre-commit", "bash"})
# Match tests.helpers' repository isolation without importing test dependencies.
GIT_ENVIRONMENT_NAMES = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_CEILING_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_CONFIG",
    "GIT_CONFIG_COUNT",
    "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_NOSYSTEM",
    "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_SYSTEM",
    "GIT_DIR",
    "GIT_DISCOVERY_ACROSS_FILESYSTEM",
    "GIT_GLOB_PATHSPECS",
    "GIT_GRAFT_FILE",
    "GIT_ICASE_PATHSPECS",
    "GIT_IMPLICIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_LITERAL_PATHSPECS",
    "GIT_NAMESPACE",
    "GIT_NOGLOB_PATHSPECS",
    "GIT_NO_REPLACE_OBJECTS",
    "GIT_OBJECT_DIRECTORY",
    "GIT_PREFIX",
    "GIT_REPLACE_REF_BASE",
    "GIT_SHALLOW_FILE",
    "GIT_WORK_TREE",
)
GIT_CONFIG_PREFIXES = ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")
DIFF_COMMON = (
    "diff",
    "--inter-hunk-context=0",
    "--no-ext-diff",
    "--no-textconv",
    "--no-color",
    "--no-renames",
    "--src-prefix=a/",
    "--dst-prefix=b/",
)
C_RULES_DIFF = (
    "diff",
    "--inter-hunk-context=0",
    "--no-ext-diff",
    "--no-textconv",
    "--no-color",
    "--find-renames",
    "--diff-filter=AMR",
    "--src-prefix=a/",
    "--dst-prefix=b/",
)
MAX_PATHS = 2000
# Depth of macros that end in a call of another macro of the same file.
MAX_MACRO_CHAIN = 8
# 160 displayed characters keep a bad value readable in a terminal diagnostic.
MAX_WAIVER_ECHO_CHARS = 160
# Fits 4096 path + 1024 reason characters even at 12 JSON characters each.
MAX_UNREAD_WAIVER_CHARS = 65536
MAX_CLAIM_COMMITS = 1000
# Bound environment iteration with ample headroom above hundreds of entries.
MAX_ENV_ENTRIES = 16384
MAX_JSON_KEYS = 2000
MAX_COMMAND_ARGS = 2000
MAX_DIAGNOSTIC_KEY = 256
EXTRA_KEY_SAMPLE_SIZE = 5
RUN_TIMEOUT = 1800
C_RULES_TIMEOUT = 300
DOCSTRINGS_TIMEOUT = 300
CLEANUP_TIMEOUT = 30
REAP_TIMEOUT = 10
SEMGREP_SCAN = REPO_ROOT / "scripts" / "semgrep_scan.sh"
SEMGREP_FFMPEG_RULES = REPO_ROOT / ".semgrep-ffmpeg.yml"
_DEADLINE: ContextVar[float | None] = ContextVar("deadline", default=None)
_TODAY: Callable[[], date] = date.today
CONFIG = ".forgejo/pre-commit/config.yaml"
ENGINE_SCRIPT = ".config/lefthook/engine.sh"
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
HUNK_RANGES = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
HUNK_LENGTHS = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
GIT_QUOTED_ESCAPE = re.compile(r'\\([0-3][0-7]{2}|[abtnvfr"\\])')
GIT_ESCAPE_BYTES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
REFERENCE = re.compile(r"^[^:\n]+?[:-]\d+[:-](.*)$")
FUNCTION = re.compile(r"^(?:[A-Za-z_]\w*[ *]+)+[A-Za-z_]\w*\([^();{}]*\)\s*\{")
CONTROL = re.compile(r"(?:}\s*)?(?:(?:else\s+)?(?:if|for|while|switch)\s*\(.*\)|else|do)")
C_NONCODE = re.compile(
    # A literal ends at its line, so the apostrophe of "#error don't" hides no later code.
    r'/\*.*?(?:\*/|\Z)|//[^\n]*|"(?:\\.|[^"\\\n])*(?:"|\\?\Z|(?=\n))'
    r"|\'(?:\\.|[^\'\\\n])*(?:\'|\\?\Z|(?=\n))"
    # Numbers match so that a digit separator opens no literal.
    r"|(?<![\w$])\.?[0-9](?:[eEpP][+-]|\'[0-9A-Za-z_]|[\w$.])*",
    re.DOTALL | re.MULTILINE,
)
FIX_MESSAGE = re.compile(
    r"\b(?:fix(?:es|ed)?|bugs?|regressions?|misalign(?:s|ed|ment)?|crash(?:es|ed)?"
    r"|overflow(?:s|ed)?|overreads?|leak(?:s|ed)?|wrong|incorrect(?:ly)?|broken"
    r"|truncat(?:e|es|ed|ion)|past\s+the\s+end|out(?:\s+|\s*-\s*)of(?:\s+|\s*-\s*)bounds"
    r"|(?<!maybe-)(?<!sometimes-)uninitiali[sz]ed|use(?:\s+|\s*-\s*)after(?:\s+|\s*-\s*)free"
    r"|double(?:\s+|\s*-\s*)free|null\s+dereferences?|null\s+pointer\s+dereferences?"
    r"|(?:division|divide)\s+by\s+zero|undefined\s+behaviou?r|deadlock(?:s|ed)?"
    r"|segfault(?:s|ed)?|segmentation\s+faults?|(?:memory|heap|stack)\s+corruption|oob)\b",
    re.IGNORECASE,
)
LAVFI_PREFIX = re.compile(r"^(?:vf|af|vsrc|asrc|avf|avsrc|vsink|asink|f)_")
FUNCTION_NAME = re.compile(r"([A-Za-z_]\w*)\s*\(")
C_CONTROL_WORDS = frozenset({"if", "while", "for", "switch", "return", "sizeof"})
WORD = re.compile(r"[A-Za-z0-9_]+")
SOURCE_SUFFIXES = (".c", ".h", ".asm", ".S")
DIAGNOSTIC_FLAG = re.compile(r"(?<![\w-])-W[A-Za-z0-9#][A-Za-z0-9#+=_-]*")
WORKAROUND_WORDING = re.compile(
    r"\b(work(s|ed)?(?:\s+|-)?around|false(?:\s+|-)positives?"
    r"|silence[sd]?|suppress(es|ed)?|spurious)\b",
    re.IGNORECASE,
)
DIAGNOSTIC_CITATION = re.compile(
    r"https?://(gcc\.gnu\.org/bugzilla/|bugs\.llvm\.org/"
    r"|github\.com/llvm/llvm-project/issues/|godbolt\.org/)\S+"
    r"|^Reproducer:[ \t]*\S",
    re.IGNORECASE | re.MULTILINE,
)
VERIFICATION_CLAIM = re.compile(
    r"\b(pass(?:es|ed)?\s+all\s+(?:the\s+)?(?:fate\s+|unit\s+)?tests"
    r"|(?:all|every)\s+(?:the\s+)?(?:fate\s+|unit\s+)?tests?\s+pass(?:es|ed)?"
    r"|(?:fully|thoroughly)\s+(?:tested|verified)"
    r"|no\s+(?:performance\s+)?regressions?(?!\s+test(?:s|ing|ed)?\b)"
    r"|(?:completely|100%)\s+(?:safe|verified|tested))\b",
    re.IGNORECASE,
)
NEGATED_CLAIM = re.compile(
    r"(?:\bnot|\bnever|\bcannot|n't|\bwithout)\s+(?:been\s+|be\s+)?$", re.IGNORECASE
)
SAFETY_REASON = re.compile(r"\s+(?:because|since)\b", re.IGNORECASE)
SCOPE_CLAIM = re.compile(
    r"\b(?:(?:both|all)\s+(?:\w+(?:\s+|-)){0,2}?"
    r"(?:loops?|callers?|call(?:\s+|-)sites?|branches|paths|cases"
    r"|functions|uses|instances|places|sites|occurrences)"
    r"|(?:every|each)\s+(?:\w+(?:\s+|-)){0,2}?"
    r"(?:branch(?:es)?|(?:loop|caller|call(?:\s+|-)site|path|case"
    r"|function|use|instance|place|site|occurrence)s?))\b",
    re.IGNORECASE,
)
CODING = r"(?:encod|decod|transcod)\w*"
SPEED_CLAIM = re.compile(
    rf"\b(?:{CODING}\s+(?:is\s+|runs\s+|gets\s+|becomes\s+)?"
    r"(?:\d+(?:\.\d+)?\s*(?:x|%|times)\s+)?(?:faster|quicker)"
    rf"|(?:faster|quicker)\s+{CODING}"
    rf"|{CODING}\s+speed-?ups?"
    rf"|speeds?\s+up\s+(?:the\s+)?{CODING}"
    rf"|end-to-end\s+(?:{CODING}\s+)?(?:speed(?:-?ups?)?|performance|throughput))\b",
    re.IGNORECASE,
)
SPEED_NEGATION = re.compile(
    r"(?:\bnot|\bnever|\bcannot|\bwithout|\bno|n't)\b(?:[^.;!?]|(?<=\d)\.(?=\d))*$",
    re.IGNORECASE,
)
END_TO_END_MEASURE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:fps|frames/s)\b|(?<![\w-])-benchmark\b|\bbench:\s*utime="
    r"|\bspeed=\s*\d|\bhyperfine\b",
    re.IGNORECASE,
)
ERROR_SCOPE_VERB = re.compile(
    r"(?:propagat(?:e|es|ed|ing)|return(?:s|ed|ing)?|check(?:s|ed|ing)?|"
    r"handl(?:e|es|ed|ing)|report(?:s|ed|ing)?|forward(?:s|ed|ing)?|"
    r"catch(?:es|ing)?|caught)(?![-\w])",
    re.IGNORECASE,
)
ERROR_SCOPE_NOMINAL_VERB = re.compile(
    r"(?:add(?:s|ed|ing)?|fix(?:es|ed|ing)?|improv(?:e|es|ed|ing)|"
    r"rework(?:s|ed|ing)?|complet(?:e|es|ed|ing))(?![-\w])",
    re.IGNORECASE,
)
ERROR_SCOPE_CLAUSE_SPLIT = re.compile(r"[,;]|\s+and\s+", re.IGNORECASE)
ERROR_SCOPE_NOUN = re.compile(r"\b(?:errors?|failures?)\b", re.IGNORECASE)
ERROR_NOMINAL_NOUN = re.compile(
    r"\b(?:error|failure)\s+(?:handling|propagation|checks?|checking|reporting)\b",
    re.IGNORECASE,
)
ERROR_COMPOUND_NOUN = re.compile(
    r"\s+(?:resilience|concealment|callbacks?|strings?|messages?|texts?|logs?|names?|tables?)\b",
    re.IGNORECASE,
)
ERROR_CLAUSE_NONCLAIM = re.compile(
    r"\b(?:no\s+(?:errors?|failures?)|instead\s+of|unchanged|no\s+more\s+than)\b",
    re.IGNORECASE,
)
ERROR_ABBREVIATION = re.compile(r"(?<![\w.])(?:e\.g|i\.e|cf|vs|etc)$", re.IGNORECASE)
ERROR_BODY_TRAILER = re.compile(
    r"^[A-Za-z][A-Za-z0-9-]*(?:-by:.*|:\s+(?:<?https?://\S+.*|"
    r"[^\s<>@]+@[^\s<>@]+\s*|[^<>]*<[^\s<>@]+@[^\s<>@]+>\s*))$",
    re.IGNORECASE,
)
ERROR_SCOPE_EXCLUSION = re.compile(
    r"\b(?:remain(?:s)? outside|stay(?:s)? outside|outside this change|outside the change|"
    r"outside this commit|outside this series|out of scope|left for a follow-up|"
    r"left to a follow-up|not covered by this change|not handled by this change|"
    r"remain(?:s)? unhandled|stay(?:s)? unhandled|remain(?:s)? unchecked|"
    r"stay(?:s)? unchecked|remain(?:s)? ignored|stay(?:s)? ignored|"
    r"remain(?:s)? unchanged|stay(?:s)? unchanged)\b",
    re.IGNORECASE,
)
ERROR_SCOPE_CONDITIONAL_EXCLUSION = re.compile(
    r"\b(?:is unchanged|are unchanged|as on master|as before)\b",
    re.IGNORECASE,
)
ERROR_SCOPE_OTHER_MARKER = re.compile(
    r"\b(?:other|remaining|rest|existing)\b",
    re.IGNORECASE,
)
ERROR_SCOPE_BEHAVIOUR_NOUNS = frozenset(
    {"behavior", "behaviour", "path", "paths", "case", "cases", "site", "sites"}
)
ERROR_SCOPE_COMPLETENESS = re.compile(
    r"\bno other(?:\s+\S+){0,2}\s+(?:errors?|failures?)\b.*\b(?:remain(?:s)?|is left)\b",
    re.IGNORECASE,
)
ERROR_SCOPE_QUALIFIER_NOUN = re.compile(
    r"\b(?:errors?|failures?|paths?|cases?|sites?|behaviou?r|handling)\b",
    re.IGNORECASE,
)
# Exact upstream category headers allowed to block added lines. Keep this an
# allow-list: heuristic and newly introduced categories require human review.
# Whitespace and K&R formatting are enforced separately by developer.texi rules.
PATCHECK_BLOCKING_CATEGORIES = frozenset(
    {
        "double ;",
        "common typos",
        "useless casts",
        "useless #if",
        "useless if()",
        "useless & [0]",
        "empty comment",
        "inconsistent doxygen syntax",
        "Misformatted doxygen comment",
        "duplicate word",
        "can be simplified to ++",
        "can be simplified to --",
        "Please use av_malloc",
        "Please use av_assert0, av_assert1 or av_assert2",
        "missing const for pix_fmts array",
        "missing const for sample_fmts array",
        "missing const for supported_framerates array",
        "missing const for channel_layouts array",
        "missing NULL_IF_CONFIG_SMAL",
    }
)


@dataclass(frozen=True, slots=True)
class RunResult:
    """One bounded command's arguments, exit status and captured output."""

    args: tuple[str, ...]
    returncode: int
    stdout: str
    timed_out: bool = False
    stdout_bytes: bytes = b""
    started: bool = True


@dataclass(frozen=True)
class UnreadWaiver:
    """One exact-path unread-file exception evaluated against the run's date."""

    path: str
    reason: str
    category: str
    expires: date
    expired: bool


@dataclass(frozen=True)
class Waivers:
    """Reasons that waive single upstream checks; a blank reason waives nothing."""

    no_test: str = ""
    no_revert_proof: str = ""
    claim: str = ""
    doc: str = ""
    test_program: str = ""
    c_rule: str = ""
    docstring: str = ""
    unread: tuple[UnreadWaiver, ...] = ()
    revert_proofs: tuple[Path, ...] = ()


@dataclass
class Step:
    """One independently collected check, with an effective exit status."""

    name: str
    rc: int
    output: str


def _validate_executable(argv: list[str]) -> None:
    if not argv or Path(argv[0]).name not in ALLOWED_EXECUTABLES:
        raise ValueError(f"executable refused: {argv[0] if argv else '<empty>'!r}")


def _remaining(timeout: float) -> float:
    deadline = _DEADLINE.get()
    if deadline is None:
        return timeout
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise RuntimeError("overall deadline exhausted")
    return min(timeout, remaining)


def _reap_timeout(
    process: subprocess.Popen[bytes],
    argv: list[str],
    partial_output: bytes | None = None,
    partial_errors: bytes | None = None,
) -> RunResult:
    """Kill a timed-out process group and bound the remaining pipe drain."""
    kill_process_group(process)
    try:
        output, errors = process.communicate(timeout=_remaining(REAP_TIMEOUT))
    except subprocess.TimeoutExpired as error:
        output = error.output if error.output is not None else partial_output
        errors = error.stderr if error.stderr is not None else partial_errors
        text = _run_output(output or b"", errors, 124)
        return RunResult(
            tuple(argv),
            124,
            text + "\ncommand timed out (descendant kept the pipe open)\n",
            timed_out=True,
        )
    text = _run_output(output, errors, 124)
    if process.returncode == -signal.SIGKILL:
        return RunResult(tuple(argv), 124, text + "\ncommand timed out\n", timed_out=True)
    return RunResult(tuple(argv), process.returncode, text, timed_out=True)


def _command_environment(source: Mapping[str, str], cwd: Path) -> dict[str, str]:
    """Refuse oversized command environments before preserving bounded isolated entries."""
    if len(source) > MAX_ENV_ENTRIES:
        raise ValueError(
            f"command environment exceeds MAX_ENV_ENTRIES={MAX_ENV_ENTRIES}: {len(source)}"
        )
    environment = {
        name: value
        for name, value in list(source.items())[:MAX_ENV_ENTRIES]
        if name not in GIT_ENVIRONMENT_NAMES and not name.startswith(GIT_CONFIG_PREFIXES)
    }
    environment["PRE_COMMIT_NO_CONCURRENCY"] = "1"
    environment["PWD"] = str(cwd.resolve())
    return environment


def decode_git_output(output: bytes) -> str:
    """Decode Git stdout with filesystem escaping so filename bytes round-trip in argv."""
    return os.fsdecode(output)


def display_text(text: str) -> str:
    """Escape lone surrogates for display without changing Git or record transport."""
    return text.encode("utf-8", errors="backslashreplace").decode("utf-8")


def emit_text(text: str, stream) -> None:
    """Emit display text in the stream's codec without changing the caller's status."""
    try:
        encoding = getattr(stream, "encoding", None) or "utf-8"
        text = display_text(text).encode(encoding, errors="backslashreplace").decode(encoding)
        stream.write(text)
        stream.flush()
    except Exception:
        # Emission is best effort; even a broken stream must retain the decided status.
        return


def finish_process_output() -> None:
    """Flush original process streams and retire failed ones before interpreter shutdown."""
    for name, stream in _PROCESS_STREAMS[:2]:
        if stream is None or getattr(sys, name) is not stream:
            continue
        try:
            stream.flush()
        except (OSError, ValueError):
            # Do not let interpreter cleanup retry a failed process-owned stream.
            setattr(sys, name, None)


class DisplayArgumentParser(argparse.ArgumentParser):
    """Keep parser formatting plain and escape text at the shared output boundary."""

    def __init__(self, *args, **kwargs) -> None:
        """Disable parser and formatter colour through their available constructor switches."""
        if "color" in inspect.signature(argparse.ArgumentParser).parameters:
            kwargs["color"] = False
            formatter = kwargs.get("formatter_class", argparse.HelpFormatter)
            if "color" in inspect.signature(formatter).parameters:
                kwargs["formatter_class"] = functools.partial(formatter, color=False)
        super().__init__(*args, **kwargs)

    def _print_message(self, message: str | None, file=None) -> None:
        """Render parser messages without changing the arguments being parsed."""
        if message:
            emit_text(message, sys.stderr if file is None else file)


def _run_output(
    output: bytes, errors: bytes | None, returncode: int, *, git_stdout: bool = False
) -> str:
    """Decode machine stdout alone on success and include separate stderr on failure."""
    if returncode == 0 and git_stdout:
        return decode_git_output(output)
    if returncode and errors:
        output += errors
    return output.decode("utf-8", errors="replace")


def _compose_argv(
    argv: list[str], git_attr_source: str | None, git_settings: tuple[str, ...]
) -> list[str]:
    """Build a fresh command argv with optional Git -c and attr-source globals."""
    if not argv:
        return []
    settings = [item for setting in git_settings for item in ("-c", setting)]
    attr_options = (
        ["--no-replace-objects", f"--attr-source={git_attr_source}"]
        if git_attr_source is not None
        else []
    )
    return [argv[0], *settings, *attr_options, *argv[1:]]


def _run(  # noqa: PLR0913 - keep the optional Git attribute source explicit.
    argv: list[str],
    cwd: Path,
    data: str | bytes | None = None,
    timeout: float = 60,
    *,
    allow_any_executable: bool = False,
    git_attr_source: str | None = None,
    git_settings: tuple[str, ...] = (),
) -> RunResult:
    """Run a bounded isolated tool; optional git_settings insert -c pairs after the executable."""
    if not allow_any_executable:
        try:
            _validate_executable(argv)
        except ValueError as error:
            return RunResult(tuple(argv), 2, str(error), started=False)
    argv = _compose_argv(argv, git_attr_source, git_settings)
    if _DEADLINE.get() is not None:
        timeout = min(timeout, _remaining(timeout + REAP_TIMEOUT) - REAP_TIMEOUT)
        if timeout <= 0:
            raise RuntimeError("overall deadline exhausted (reap budget reserved)")
    try:
        environment = _command_environment(os.environ, cwd)
    except ValueError as error:
        return RunResult(tuple(argv), 2, str(error), started=False)
    with subprocess.Popen(  # nosec B603 - _validate_executable enforces the tool allow-list.
        argv,
        cwd=cwd,
        env=environment,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE if Path(argv[0]).name == "git" else subprocess.STDOUT,
        start_new_session=True,
        shell=False,
    ) as process:
        try:
            output, errors = process.communicate(
                os.fsencode(data) if isinstance(data, str) else data, timeout=timeout
            )
            return RunResult(
                tuple(argv),
                process.returncode,
                _run_output(
                    output, errors, process.returncode, git_stdout=Path(argv[0]).name == "git"
                ),
                stdout_bytes=output,
            )
        except subprocess.TimeoutExpired as error:
            return _reap_timeout(process, argv, error.output, error.stderr)
        except KeyboardInterrupt:
            _reap_timeout(process, argv)
            raise


def _git_result(tree: Path, *args: str) -> RunResult:
    """Return checked Git bytes and text or raise with the captured failure."""
    result: RunResult = _run(["git", *args], tree)
    if result.returncode or result.timed_out:
        timeout = " (timed out)" if result.timed_out else ""
        raise RuntimeError(
            f"git {shlex.join(args)}: rc={result.returncode}{timeout}\n{result.stdout}"
        )
    return result


def _git(tree: Path, *args: str) -> str:
    """Return Git output or raise an error with the command's captured result."""
    return _git_result(tree, *args).stdout


def _status(tree: Path) -> str:
    return _git(tree, "status", "--porcelain=v1", "-z", "--untracked-files=all")


def _prepare(tree: Path, base: str, head: str) -> tuple[str, str]:
    root = Path(_git(tree, "rev-parse", "--show-toplevel").strip()).resolve()
    if root != tree:
        raise RuntimeError("--tree must name the worktree root")
    if _status(tree):
        raise RuntimeError("dirty tree refused (tracked, staged or untracked files); no stash used")
    refs = [
        _git(tree, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").strip()
        for ref in (base, head, "HEAD")
    ]
    if refs[1] != refs[2]:
        raise RuntimeError("--head must be the checked-out HEAD; checkout that revision first")
    _git(tree, "merge-base", "--is-ancestor", refs[0], refs[1])
    _changed_paths(tree, refs[0], refs[1])
    return refs[0], refs[1]


def _base_file(tree: Path, base: str, name: str, scratch: Path) -> Path:
    """Extract the exact base blob bytes for configuration and script consumers."""
    target = scratch / Path(name).name
    target.write_bytes(_git_result(tree, "show", f"{base}:{name}").stdout_bytes)
    target.chmod(0o700)
    return target


def _pre_commit() -> str:
    """Find pre-commit on PATH once per step."""
    executable = shutil.which(PRE_COMMIT)
    if not executable:
        raise RuntimeError("pre-commit not found: install pre-commit on PATH")
    return str(Path(executable).absolute())


def _precommit(tree: Path, base: str, head: str, scratch: Path) -> Step:
    """Run the resolved pre-commit in a disposable worktree and discard edits."""
    executable = _pre_commit()
    config = _base_file(tree, base, CONFIG, scratch)
    argv = [executable, "run", "-c", str(config), "--from-ref", base, "--to-ref", head]
    worktree = scratch / "hook-tree"
    deadline = _DEADLINE.get()
    # Reserve part of the overall budget for removing the disposable worktree.
    token = _DEADLINE.set(None if deadline is None else deadline - CLEANUP_TIMEOUT)
    try:
        _git(tree, "worktree", "add", "--detach", str(worktree), head)
        result = _run(argv, worktree, timeout=600)
        changed = bool(_status(worktree))
    finally:
        _DEADLINE.reset(token)
        try:
            if worktree.exists():
                _git(tree, "worktree", "remove", "--force", str(worktree))
        finally:
            _git(tree, "worktree", "prune")
    output = f"$ {shlex.join(argv)}\ncommand rc: {result.returncode}\n{result.stdout}"
    if changed:
        output += "\nfixer modified files: failure; disposable worktree discarded\n"
    return Step("pre-commit", result.returncode or int(changed), output)


def _commit_messages(tree: Path, base: str, head: str, scratch: Path) -> Step:
    tool = _base_file(tree, base, "tools/check_commit_msg.sh", scratch)
    argv = ["bash", str(tool), f"{base}..{head}"]
    result = _run(argv, tree)
    return Step("commit-msg", result.returncode, f"$ {shlex.join(argv)}\n{result.stdout}")


def _patcheck_hints(output: str) -> tuple[int, str]:
    """Block allow-listed added-line categories; retain other hints for review."""
    findings, reports, category = 0, [], "unknown"
    for line in ANSI.sub("", output).splitlines():
        match = REFERENCE.match(line)
        source = match[1] if match and not line.startswith("+") else line
        added = source.startswith("+") and not source.startswith("+++ ")
        if added:
            blocking = category in PATCHECK_BLOCKING_CATEGORIES
            findings += int(blocking)
            label = "finding" if blocking else "hint (review)"
            reports.append(f"{label}: {category}: {line}")
        else:
            if not match and line.strip() and not line.startswith(("+", "-", " ", "\t")):
                category = line.strip()
            reports.append(f"informational: {line}")
    return int(findings > 0), "\n".join(reports)


def _patcheck(tree: Path, base: str, head: str, scratch: Path) -> Step:
    tool = _base_file(tree, base, "tools/patcheck", scratch)
    patch = _git(tree, "format-patch", "--stdout", f"{base}..{head}")
    result = _run(["bash", str(tool)], scratch, patch)
    rc, output = _patcheck_hints(result.stdout)
    return Step("patcheck", result.returncode or rc, f"command rc: {result.returncode}\n{output}")


def _added_lines(patch: str) -> set[int]:
    """Collect added physical line numbers from zero-context diff hunks."""
    added = set()
    for line in patch.splitlines():
        match = HUNK.match(line)
        if match:
            start, count = int(match[1]), int(match[2] or "1")
            added.update(range(start, start + count))
    return added


def _deleted_lines(patch: str) -> set[int]:
    """Map deletion-only hunks to their preceding new-file line, or 1 at top of file."""
    deleted = set()
    for line in patch.splitlines():
        match = HUNK.match(line)
        if match and match[2] == "0":
            deleted.add(max(1, int(match[1])))
    return deleted


def _c_splice_lines(source: str) -> tuple[str, list[int]]:
    """Remove phase-2 splices and map every logical character to its physical offset."""
    parts: list[str] = []
    offsets: list[int] = []
    start = 0
    splices = list(re.finditer(r"\\\r?\n", source))
    for index in range(len(splices)):
        splice = splices[index]
        parts.append(source[start : splice.start()])
        offsets.extend(range(start, splice.start()))
        start = splice.end()
    parts.append(source[start:])
    offsets.extend(range(start, len(source)))
    return "".join(parts), offsets


def _c_mask_noncode(source: str, code_splices: set[int]) -> tuple[list[str], set[int], list[str]]:
    """Mask logical noncode and exclude splices strictly inside comments and literals."""
    parts: list[str] = []
    prefixes: list[str] = []
    spanning: set[int] = set()
    offset, line = 0, 0
    matches = [match for match in C_NONCODE.finditer(source) if match[0][0] in "/\"'"]
    for index in range(len(matches)):
        match = matches[index]
        code_splices.difference_update(range(match.start() + 1, match.end()))
        prefix = source[offset : match.start()]
        parts.append(prefix)
        prefixes.append(prefix)
        line += prefix.count("\n")
        last = line + match[0].count("\n")
        if match[0].startswith("/*"):
            spanning.update(range(line, last))
        masked = re.sub(r"[^\n]", " ", match[0])
        parts.append(masked)
        prefixes.append(masked if match[0].startswith("/") else match[0])
        offset, line = match.end(), last
    parts.append(source[offset:])
    prefixes.append(source[offset:])
    return "".join(parts).split("\n"), spanning, "".join(prefixes).split("\n")


def _c_code_splices(logical: str, offsets: list[int]) -> set[int]:
    """Locate removed splice runs between two non-blank logical bytes via the phase-2 map."""
    blanks = " \t\f\v\r\n"
    return {
        index
        for index in range(1, len(offsets))
        if offsets[index] > offsets[index - 1] + 1
        and logical[index - 1] not in blanks
        and logical[index] not in blanks
    }


def _c_lex_lines(
    source: str, reject_token_splices: bool = False, positions: bool = False
) -> tuple[list[str], list[str], list[int]]:
    """Project phase-2 code masks; third tuple element lists directive lines only when positions."""
    logical, offsets = _c_splice_lines(source)
    splices = _c_code_splices(logical, offsets) if reject_token_splices else set()
    code, spanning, prefixes = _c_mask_noncode(logical, splices)
    directives: list[list[str]] = []
    directive_lines: list[int] = []
    continued = False
    offset = 0
    last_counted = 0
    line_num = 0
    for index in range(len(code)):
        end = offset + len(code[index])
        starts = code[index].lstrip(" \t\r\v\f").startswith("#") and prefixes[index].lstrip(
            " \t\r\v\f"
        ).startswith("#")
        if continued or starts:
            splices.difference_update(range(offset, end + 1))
            if not continued:
                directives.append([code[index]])
                if positions:
                    phys = offsets[offset]
                    line_num += source.count("\n", last_counted, phys)
                    directive_lines.append(line_num)
                    last_counted = phys
            elif positions:
                directives[-1].append(code[index])
            continued = index in spanning
            code[index] = " " * len(code[index])
        offset = end + 1
    if splices:
        raise ValueError("line splice inside code between two non-blank bytes is not supported")
    masked = "\n".join(code)
    physical = list(re.sub(r"[^\r\n]", " ", source))
    for index in range(len(offsets)):
        physical[offsets[index]] = masked[index]
    texts = [" ".join(parts) for parts in directives]
    return "".join(physical).split("\n"), texts, directive_lines


def _code_lines(source: str) -> list[str]:
    """Return physical C code lines with comments, literals and logical directives masked."""
    return _c_lex_lines(source, positions=False)[0]


def _line_rules(raw: str, code: str, previous: str) -> list[str]:
    rules = []
    if "\t" in raw:
        rules.append("TAB character")
    if raw.rstrip(" \t\r\v\f") != raw:
        rules.append("trailing whitespace")
    if FUNCTION.match(code):
        rules.append("K&R function opening brace must be on its own line")
    if code.strip() == "{" and CONTROL.fullmatch(previous):
        rules.append("K&R control opening brace must be on the header line")
    return rules


def _file_rules(path: str, source: str, added: set[int]) -> tuple[int, list[str]]:
    lines = source.split("\n")
    code, directives, starts = _c_lex_lines(source, positions=True)
    findings, reports, previous = 0, [], ""
    for number, (raw, clean) in enumerate(zip(lines, code, strict=True), 1):
        rules = _line_rules(raw, clean, previous)
        for rule in rules:
            if number in added:
                findings += 1
                reports.append(f"finding: {path}:{number}: {rule}")
            elif rule in ("TAB character", "trailing whitespace"):
                reports.append(f"pre-existing (untouched): {path}:{number}: {rule}")
        if clean.strip():
            previous = clean.strip()
    numbered = zip(starts, directives, strict=True)
    offsets = _c_splice_lines(source)[1]
    ordered = sorted(added)
    for word, comment, condition in repeated_conditions(source, "\n".join(code), numbered, offsets):
        number = word[0]
        fresh = any(
            bisect_left(ordered, first) < bisect_right(ordered, last)
            for first, last in (word, comment)
        )
        findings += fresh
        label = "finding" if fresh else "pre-existing (untouched)"
        reports.append(
            f"{label}: {path}:{number}: else comment repeats the condition of its if: {condition}"
        )
    return findings, reports


def _changed_paths(tree: Path, base: str, head: str, *patterns: str, status: str = "") -> list[str]:
    names = _git(
        tree,
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        *([f"--diff-filter={status}"] if status else []),
        "--name-only",
        "-z",
        base,
        head,
        "--",
        *patterns,
    ).split("\0")
    paths = list(filter(None, names))
    if len(paths) > MAX_PATHS:
        raise RuntimeError(f"changed paths exceed MAX_PATHS={MAX_PATHS}: {len(paths)}")
    return paths


def _mechanical(tree: Path, base: str, head: str) -> Step:
    """Check added C and header lines against mechanical formatting rules."""
    names = _changed_paths(tree, base, head, "*.c", "*.h", status="AM")
    findings, reports = 0, []
    for name in names:
        patch = _git(tree, *DIFF_COMMON, "-U0", base, head, "--", name)
        source = _git(tree, "show", f"{head}:{name}")
        count, lines = _file_rules(name, source, _added_lines(patch))
        findings += count
        reports.extend(lines)
    reports.append(f"{findings} added-line finding(s); developer.texi: Code formatting conventions")
    return Step("developer.texi", int(findings > 0), "\n".join(reports))


FATE_PATTERNS = (
    ("variable", re.compile(r"^([A-Z][A-Z0-9_]*)\s*(\+=|:=|=)\s*(.*)$")),
    ("registration", re.compile(r"^([A-Z][A-Z0-9_]*)-(\$\(.+?|yes)\s*\+=\s*(.*)$")),
    ("command", re.compile(r"^(.+?)\s*:\s*CMD\s*=\s*(.*)$")),
    ("open", re.compile(r"^(?:ifeq|ifneq|ifdef|ifndef)\b.*$")),
    ("else", re.compile(r"^else\b.*$")),
    ("close", re.compile(r"^endif\s*(?:#.*)?$")),
    ("define", re.compile(r"^define\s+\S+.*$")),
    ("endef", re.compile(r"^endef\s*(?:#.*)?$")),
)
FATE_VARIABLE = re.compile(r"\$\(([A-Z][A-Z0-9_]*)\)")
FATE_TOKEN_BUDGET = 4096
FATE_CHAR_BUDGET = 65536
LAVFI_FORMAT = re.compile(r"(?:^|\s)-f\s+lavfi(?=\s|$)")
LAVFI_OPTION = re.compile(r"^-[\w:]+$")
LAVFI_NAME = re.compile(r"""^["']?([a-z0-9_]+)(?=[=,;\s"']|$)""")
FATE_REQUIRED = ("LAVFI_INDEV", "WRAPPED_AVFRAME_DECODER")


@dataclass(frozen=True)
class FateLine:
    """A logical make line and its inclusive physical source range."""

    text: str
    first: int
    last: int


@dataclass(frozen=True)
class FateToken:
    """One target token with the physical lines that contributed it."""

    text: str
    lines: frozenset[int]


@dataclass(frozen=True)
class FateEntry:
    """One command or registration with target provenance and dependency tokens."""

    line: FateLine
    target: FateToken
    deps: frozenset[str] = frozenset()
    command: str = ""
    provenance: frozenset[int] = frozenset()
    classified: bool = True


@dataclass
class FateFile:
    """File-local variable state, registrations, commands and unexpanded templates."""

    variables: dict[str, list[FateToken]] = field(default_factory=dict)
    registrations: dict[str, list[FateEntry]] = field(default_factory=dict)
    commands: dict[str, list[FateEntry]] = field(default_factory=dict)
    templates: list[FateLine] = field(default_factory=list)
    simple: set[str] = field(default_factory=set)
    overflows: set[int] = field(default_factory=set)
    macros: frozenset[str] = frozenset()
    needs_macros: bool = False


@dataclass(frozen=True)
class FateContext:
    """Inject base source, deletion positions and macros into the pure file checker."""

    base: str | None = None
    deleted: frozenset[int] = frozenset()
    macros: frozenset[str] = frozenset()


@dataclass
class FateReport:
    """Accumulate independent file diagnostics and lavfi classification counts."""

    checked: int = 0
    audio: int = 0
    unclassified: int = 0
    findings: int = 0
    unresolved: int = 0
    lines: list[str] = field(default_factory=list)


@dataclass
class FateCondition:
    """One conditional branch with explicit polarity and source provenance."""

    deps: frozenset[str]
    positive: bool | None
    lines: frozenset[int]
    active: bool = True


def _fate_uncomment(text: str) -> str:
    """Strip only make comments whose hash is preceded by an even backslash run."""
    slashes = 0
    for index, char in enumerate(text):
        if char == "#" and slashes % 2 == 0:
            return text[:index]
        slashes = slashes + 1 if char == "\\" else 0
    return text


def _fate_lines(source: str) -> list[FateLine]:
    """Join continuations while retaining both physical endpoints."""
    lines, parts, first = [], [], 1
    for number, text in enumerate(source.splitlines(), 1):
        if not parts:
            first = number
        continued = text.endswith("\\")
        parts.append(text[:-1] if continued else text)
        if not continued:
            lines.append(FateLine(_fate_uncomment(" ".join(parts)).strip(), first, number))
            parts = []
    if parts:
        lines.append(FateLine(_fate_uncomment(" ".join(parts)).strip(), first, number))
    return lines


def _fate_kind(line: FateLine) -> tuple[str, tuple[str, ...]]:
    """Classify a logical line using only the supported positive patterns."""
    for kind, pattern in FATE_PATTERNS:
        match = pattern.fullmatch(line.text)
        if match:
            return kind, match.groups()
    return "", ()


def _fate_characters(tokens: list[FateToken]) -> int:
    """Count token characters including the spaces needed to join them."""
    return sum(len(token.text) for token in tokens) + max(0, len(tokens) - 1)


def _fate_replace(
    token: FateToken, variables: dict[str, list[FateToken]], remaining: int, characters: int
) -> tuple[str, frozenset[int], int] | None:
    """Substitute embedded references only after checking token and character budgets."""
    parts, lines, cursor, cost, size = [], token.lines, 0, 1, 0
    for match in FATE_VARIABLE.finditer(token.text):
        replacements = variables.get(match[1])
        if replacements is None:
            continue
        cost += max(1, len(replacements)) - 1
        size += match.start() - cursor + _fate_characters(replacements)
        if cost > remaining or size > characters:
            return None
        parts.extend((token.text[cursor : match.start()], " ".join(t.text for t in replacements)))
        lines |= frozenset().union(*(t.lines for t in replacements))
        cursor = match.end()
    if cost > remaining or size + len(token.text) - cursor > characters:
        return None
    parts.append(token.text[cursor:])
    return "".join(parts), lines, cost


def _fate_expand_token(
    token: FateToken, variables: dict[str, list[FateToken]], remaining: int, characters: int
) -> tuple[list[FateToken], int] | None:
    """Expand one token's whole or embedded references within both remaining budgets."""
    match = FATE_VARIABLE.fullmatch(token.text)
    replacements = variables.get(match[1]) if match else None
    if replacements is not None:
        if len(replacements) > remaining or _fate_characters(replacements) > characters:
            return None
        return [FateToken(t.text, t.lines | token.lines) for t in replacements], len(replacements)
    result = _fate_replace(token, variables, remaining, characters)
    if result is None:
        return None
    text, lines, cost = result
    expanded: list[FateToken] = []
    for item in re.finditer(r"\S+", text):
        if len(expanded) == remaining:
            return None
        expanded.append(FateToken(item[0], lines))
    return expanded, cost


def _fate_expand_pass(
    tokens: list[FateToken], variables: dict[str, list[FateToken]]
) -> list[FateToken] | None:
    """Bound each expansion pass by tokens and characters while retaining provenance."""
    expanded: list[FateToken] = []
    spent = characters = 0
    for token in tokens:
        result = _fate_expand_token(
            token, variables, FATE_TOKEN_BUDGET - spent, FATE_CHAR_BUDGET - characters
        )
        if result is None:
            return None
        replacements, cost = result
        spent += cost
        characters += _fate_characters(replacements) + bool(expanded and replacements)
        if characters > FATE_CHAR_BUDGET:
            return None
        expanded.extend(replacements)
    return expanded


def _fate_expand(
    tokens: list[FateToken],
    variables: dict[str, list[FateToken]],
    overflows: set[int] | None = None,
) -> list[FateToken]:
    """Expand whole and embedded variables within eight passes and both size budgets."""
    for _ in range(8):
        expanded = _fate_expand_pass(tokens, variables)
        if expanded is None or any(t.text == "$(EXPANSION_OVER_BUDGET)" for t in tokens):
            if overflows is not None:
                overflows.update(number for token in tokens for number in token.lines)
            break
        if expanded == tokens:
            break
        tokens = expanded
    return tokens


def _fate_tokens(text: str, line: FateLine) -> list[FateToken]:
    """Attach physical provenance to make tokens within the expansion budget."""
    tokens: list[FateToken] = []
    lines = frozenset(range(line.first, line.last + 1))
    for match in re.finditer(r"\S+", text):
        if len(tokens) == FATE_TOKEN_BUDGET:
            return [FateToken("$(EXPANSION_OVER_BUDGET)", lines)]
        tokens.append(FateToken(match[0], lines))
    return tokens


def _fate_dependencies(text: str) -> frozenset[str]:
    """Extract only literal uppercase dependency words outside make expressions."""
    plain, depth = [], 0
    for char in text:
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
        plain.append(char if depth == 0 and char not in "$()" else " ")
    return frozenset(
        word.removeprefix("CONFIG_")
        for word in "".join(plain).replace(",", " ").split()
        if re.fullmatch(r"[A-Z][A-Z0-9_]*", word)
    )


def _fate_arguments(text: str) -> list[str]:
    """Split make arguments on top-level commas with one bounded character walk."""
    parts, start, depth = [], 0, 0
    for index, char in enumerate(text):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(text[start:index].strip())
            start = index + 1
        if depth < 0:
            return []
    return [*parts, text[start:].strip()] if depth == 0 else []


def _fate_guard(text: str, macros: frozenset[str]) -> tuple[frozenset[str], bool]:
    """Grant only positive ALLYES wrappers, ignoring conditions in supported if forms."""
    for _ in range(8):
        if text == "yes":
            return frozenset(), True
        if not (text.startswith("$(") and text.endswith(")")):
            break
        args = _fate_arguments(text[2:-1])
        if not args:
            break
        call = re.fullmatch(r"call\s+([A-Z][A-Z0-9_]*)", args[0])
        if call and call[1] in {"ALLYES", *macros}:
            words = " ".join(args[1:])
            return _fate_dependencies(words), True
        if args[0].startswith("if ") and len(args) == 3 and args[1] == "no":
            text = args[2]
        elif args[0].startswith("if ") and len(args) == 2:
            text = args[1]
        else:
            break
    return frozenset(), False


def _fate_condition(line: FateLine) -> FateCondition:
    """Recognize only the six allow-listed make condition polarities."""
    positive: bool | None = None
    variable = ""
    direct = re.fullmatch(r"(ifdef|ifndef)\s+([A-Z][A-Z0-9_]*)", line.text)
    compare = re.fullmatch(
        r"(ifeq|ifneq)\s*\(\s*\$\(([A-Z][A-Z0-9_]*)\)\s*,\s*(yes)?\s*\)", line.text
    )
    if direct:
        variable, positive = direct[2], direct[1] == "ifdef"
    elif compare:
        variable = compare[2]
        positive = (compare[1] == "ifeq") == (compare[3] == "yes")
    return FateCondition(
        _fate_dependencies(variable), positive, frozenset(range(line.first, line.last + 1))
    )


def _fate_scope(conditions: list[list[FateCondition]]) -> tuple[frozenset[str], frozenset[int]]:
    """Combine current branch dependencies and enclosing conditional provenance."""
    frames = [frame for group in conditions for frame in group]
    deps = frozenset().union(*(f.deps for f in frames if f.positive == f.active))
    return deps, frozenset().union(*(f.lines for f in frames))


def _fate_branch(conditions: list[list[FateCondition]], kind: str, line: FateLine) -> None:
    """Update branch groups so a single endif closes an entire else-if chain."""
    if kind == "open":
        conditions.append([_fate_condition(line)])
    elif kind == "close" and conditions:
        conditions.pop()
    elif kind == "else" and conditions:
        conditions[-1][-1].active = False
        tail = line.text[4:].strip()
        if tail:
            conditions[-1].append(_fate_condition(FateLine(tail, line.first, line.last)))


def _fate_freeze(token: FateToken, variables: dict[str, list[FateToken]]) -> FateToken:
    """Freeze undefined references while retaining unresolved target syntax and provenance."""
    text = FATE_VARIABLE.sub(
        lambda match: match[0] if match[1] in variables else f"$(:={match[1]})", token.text
    )
    return FateToken(text, token.lines)


def _fate_assign(parsed: FateFile, line: FateLine, groups: tuple[str, ...]) -> None:
    """Expand simple values now, freezing undefined $(NAME) references as $(:=NAME)."""
    name, operator, value = groups
    if operator != "+=":
        parsed.simple.discard(name)
    if operator == ":=":
        parsed.simple.add(name)
    tokens = _fate_tokens(value, line)
    if name in parsed.simple:
        tokens = _fate_expand(tokens, parsed.variables, parsed.overflows)
        tokens = [_fate_freeze(token, parsed.variables) for token in tokens]
    previous = parsed.variables.get(name, []) if operator == "+=" else []
    characters = _fate_characters(previous) + _fate_characters(tokens) + bool(previous and tokens)
    if len(previous) + len(tokens) > FATE_TOKEN_BUDGET or characters > FATE_CHAR_BUDGET:
        parsed.overflows.add(line.first)
        tokens = [FateToken(f"$({name})", frozenset({line.first}))]
        previous = []
    parsed.variables[name] = previous + tokens


def _fate_record(
    parsed: FateFile,
    line: FateLine,
    statement: tuple[str, tuple[str, ...]],
    scope: tuple[frozenset[str], frozenset[int]],
) -> None:
    """Record every local command variant and registration with dependency provenance."""
    kind, groups = statement
    if kind == "variable":
        _fate_assign(parsed, line, groups)
    elif kind in ("registration", "command"):
        targets = groups[2] if kind == "registration" else groups[0]
        guard = _fate_expand(_fate_tokens(groups[1], line), parsed.variables, parsed.overflows)
        guard_text = " ".join(t.text for t in guard)
        calls = re.findall(r"\$\(call\s+([A-Z][A-Z0-9_]*)", guard_text)
        if kind == "registration" and any(name != "ALLYES" for name in calls):
            parsed.needs_macros = True
        dependencies, classified = _fate_guard(guard_text, parsed.macros)
        provenance = scope[1] | frozenset().union(*(t.lines for t in guard))
        for target in _fate_expand(_fate_tokens(targets, line), parsed.variables, parsed.overflows):
            if not (target.text.startswith("fate-") or "$(" in target.text):
                continue
            entry = FateEntry(
                line,
                target,
                scope[0] | dependencies,
                groups[1] if kind == "command" else "",
                provenance,
                classified,
            )
            entries = parsed.registrations if kind == "registration" else parsed.commands
            entries.setdefault(target.text, []).append(entry)


def _fate_parse(source: str, macros: frozenset[str] = frozenset()) -> FateFile:
    """Parse bounded file-local make statements without executing templates or code."""
    parsed, conditions, depth = FateFile(macros=macros), [], 0
    for line in _fate_lines(source):
        statement = _fate_kind(line)
        kind, groups = statement
        if kind == "define":
            depth += 1
        elif kind == "endef":
            depth = max(0, depth - 1)
        elif depth:
            if kind == "command" and LAVFI_FORMAT.search(groups[1]):
                parsed.templates.append(line)
        elif kind in ("open", "close", "else"):
            _fate_branch(conditions, kind, line)
        else:
            _fate_record(parsed, line, statement, _fate_scope(conditions))
    return parsed


def _fate_touched(entry: FateEntry, added: set[int]) -> bool:
    """Check registration lines plus target, variable and conditional provenance."""
    return bool(
        added.intersection(range(entry.line.first, entry.line.last + 1))
        or added & (entry.target.lines | entry.provenance)
    )


def _fate_video(
    path: str,
    command: FateEntry,
    registrations: list[FateEntry],
    touched: set[int],
    report: FateReport,
) -> None:
    """Assess missing dependencies independently for each registration variant."""
    name = command.target.text
    if not registrations and _fate_touched(command, touched):
        report.lines.append(
            f"informational: {path}:{command.line.first}: {name}: registration not found"
        )
    for registration in registrations:
        missing = " ".join(dep for dep in FATE_REQUIRED if dep not in registration.deps)
        if missing:
            changed = _fate_touched(registration, touched)
            report.findings += int(changed)
            label = "finding" if changed else "pre-existing (untouched)"
            report.lines.append(
                f"{label}: {path}:{registration.line.first}: {name}: "
                f"lavfi video input needs {missing} in its registration"
            )


def _lavfi_words(command: str) -> list[str]:
    """Join adjacent shell fragments with one linear, non-backtracking character walk."""
    words, parts, quote, escaped, active = [], [], "", False, False
    for char in command:
        if escaped:
            parts.append(char)
            escaped = False
        elif char == "\\" and quote != "'":
            escaped, active = True, True
        elif quote:
            if char == quote:
                quote = ""
            else:
                parts.append(char)
        elif char in "\"'":
            quote, active = char, True
        elif char.isspace():
            if active:
                words.append("".join(parts))
                parts, active = [], False
        else:
            parts.append(char)
            active = True
    if active:
        words.append("".join(parts))
    return words


def _lavfi_skip(words: list[str], start: int) -> tuple[int, str | None]:
    """Walk input options, consuming values only when the next word is not an option."""
    skip = start
    for index in range(start, len(words)):
        if index < skip:
            continue
        word = words[index]
        if word == "-i":
            if index + 1 < len(words):
                return index + 2, words[index + 1]
            return index + 1, None
        if word == "-f" or not LAVFI_OPTION.fullmatch(word):
            return index, None
        skip = index + 1
        if skip < len(words) and not words[skip].startswith("-"):
            skip += 1
    return len(words), None


def _lavfi_graph(graph: str) -> list[str]:
    """Collect the first filter of every chain that has no input label."""
    names = []
    for raw in graph.split(";"):
        chain = raw.lstrip()
        if chain.startswith("["):
            continue
        match = LAVFI_NAME.match(chain)
        names.append(match[1] if match else "<unresolved>")
    return names


def _lavfi_inputs(command: str) -> list[str]:
    """Collect all unlabelled lavfi chain sources with a linear shell-word walk."""
    words = _lavfi_words(command)
    names: list[str] = []
    cursor = 0
    for index in range(len(words)):
        if index < cursor:
            continue
        if words[index] == "-f" and index + 1 < len(words) and words[index + 1] == "lavfi":
            stop, graph = _lavfi_skip(words, index + 2)
            if graph is not None:
                names.extend(_lavfi_graph(graph))
                cursor = stop
    return names


def _fate_kinds(command: FateEntry, sources: dict[str, str]) -> set[str]:
    """Classify every source in one command variant without changing report counts."""
    return {sources.get(name, "unknown") for name in _lavfi_inputs(command.command)}


def _fate_command(
    path: str, command: FateEntry, sources: dict[str, str], report: FateReport
) -> bool:
    """Classify every lavfi chain, counting audio-only and unclassified variants."""
    names = _lavfi_inputs(command.command)
    kinds = {sources.get(name, "unknown") for name in names}
    if "video" in kinds:
        return True
    if not kinds or kinds - {"video", "audio"}:
        report.unclassified += 1
        report.lines.append(
            f"informational: {path}:{command.line.first}: {command.target.text}: "
            f"unclassified lavfi source: {', '.join(names) or '<unresolved>'}"
        )
    if kinds == {"audio"}:
        report.audio += 1
    return False


def _fate_target_diagnostics(
    path: str, entry: FateEntry, touched: set[int], report: FateReport, registration: bool
) -> None:
    """Report one unclassified registration or touched unresolved target."""
    name = entry.target.text
    if registration and not entry.classified:
        report.lines.append(
            f"informational: {path}:{entry.line.first}: {name}: registration guard not classified"
        )
    if "$(" in name and _fate_touched(entry, touched):
        report.unresolved += 1
        report.lines.append(f"informational: {path}:{entry.line.first}: unresolved target {name}")


def _fate_diagnostics(path: str, parsed: FateFile, touched: set[int], report: FateReport) -> None:
    """Report touched unresolved targets, templates and bounded expansion failures."""
    for line in parsed.templates:
        if touched.intersection(range(line.first, line.last + 1)):
            report.lines.append(f"informational: {path}:{line.first}: template not checked")
    for number in sorted(parsed.overflows):
        report.lines.append(
            f"informational: {path}:{number}: expansion over {FATE_TOKEN_BUDGET} tokens "
            f"or {FATE_CHAR_BUDGET} characters"
        )
    for entries in (parsed.registrations, parsed.commands):
        for variants in entries.values():
            for entry in variants:
                _fate_target_diagnostics(
                    path, entry, touched, report, entries is parsed.registrations
                )


def _fate_check(
    path: str,
    parsed: FateFile,
    added: set[int],
    sources: dict[str, str],
    base: FateFile | None = None,
) -> FateReport:
    """Check each registration against all video variants and its own touched provenance."""
    report = FateReport()
    _fate_diagnostics(path, parsed, added, report)
    for name, variants in parsed.commands.items():
        if "$(" in name:
            continue
        video = [
            entry
            for entry in variants
            if LAVFI_FORMAT.search(entry.command) and _fate_command(path, entry, sources, report)
        ]
        if not video:
            continue
        report.checked += 1
        old_video = base is not None and any(
            "video" in _fate_kinds(entry, sources) for entry in base.commands.get(name, [])
        )
        newly_video = not old_video and any(_fate_touched(entry, added) for entry in video)
        registrations = parsed.registrations.get(name, [])
        touched = added | ({entry.line.first for entry in registrations} if newly_video else set())
        _fate_video(path, video[0], registrations, touched, report)
    return report


def _fate_file(
    path: str,
    source: str,
    added: set[int],
    sources: dict[str, str],
    context: FateContext | None = None,
) -> FateReport:
    """Expose pure head/base parsing, injected catalogs and deletion-aware checking."""
    context = context or FateContext()
    base = _fate_parse(context.base, context.macros) if context.base is not None else None
    return _fate_check(
        path, _fate_parse(source, context.macros), added | context.deleted, sources, base
    )


def _fate_summary(report: FateReport, rc: int = 0) -> Step:
    """Finish every fate-deps outcome with its classification and finding totals."""
    summary = (
        f"{report.checked} lavfi video test(s) checked, {report.audio} audio skipped, "
        f"{report.unclassified} unclassified, {report.unresolved} unresolved, "
        f"{report.findings} finding(s); "
        "FATE dependencies: wrapped_avframe decoder"
    )
    return Step("fate-deps", rc or int(report.findings > 0), "\n".join([*report.lines, summary]))


def _fate_sources(source: str) -> dict[str, str]:
    """Read source classifications solely from upstream filter declarations."""
    kinds = {"v": "video", "a": "audio", "av": "mixed"}
    return {
        name: kinds[kind]
        for kind, name in re.findall(
            r"extern\s+const\s+FFFilter\s+ff_(v|a|av)src_(\w+)\s*;", source
        )
    }


def _fate_macros(source: str) -> frozenset[str]:
    """Read final direct ALLYES wrapper definitions from head tests/Makefile."""
    names = set()
    for line in _fate_lines(source):
        kind, groups = _fate_kind(line)
        if kind != "variable":
            continue
        name, operator, value = groups
        names.discard(name)
        if operator == "=" and value.startswith("$(") and value.endswith(")"):
            args = _fate_arguments(value[2:-1])
            if args and args[0] == "call ALLYES":
                names.add(name)
    return frozenset(names)


def _fate_merge(report: FateReport, result: FateReport) -> None:
    """Accumulate one file's independent diagnostics and all classification totals."""
    report.checked += result.checked
    report.audio += result.audio
    report.unclassified += result.unclassified
    report.unresolved += result.unresolved
    report.findings += result.findings
    report.lines.extend(result.lines)


def _fate_deps(tree: Path, base: str, head: str) -> Step:
    """Check changed FATE files with lazily loaded head filter and macro catalogs."""
    report, sources, macros, rc = FateReport(), None, None, 0
    try:
        names = _changed_paths(tree, base, head, "tests/fate/*.mak", status="AM")
        existing = set(
            _git(tree, "ls-tree", "-r", "--name-only", base, "--", "tests/fate").splitlines()
        )
        for name in names:
            patch = _git(tree, *DIFF_COMMON, "-U0", base, head, "--", name)
            source = _git(tree, "show", f"{head}:{name}")
            old = _git(tree, "show", f"{base}:{name}") if name in existing else None
            parsed = _fate_parse(source, macros or frozenset())
            if macros is None and parsed.needs_macros:
                macros = _fate_macros(_git(tree, "show", f"{head}:tests/Makefile"))
                parsed = _fate_parse(source, macros)
            needs_sources = parsed.templates or any(
                LAVFI_FORMAT.search(entry.command)
                for variants in parsed.commands.values()
                for entry in variants
            )
            if sources is None and needs_sources:
                sources = _fate_sources(_git(tree, "show", f"{head}:libavfilter/allfilters.c"))
            touched = _added_lines(patch) | _deleted_lines(patch)
            old_parsed = _fate_parse(old, macros or frozenset()) if old is not None else None
            _fate_merge(report, _fate_check(name, parsed, touched, sources or {}, old_parsed))
    except (OSError, RuntimeError, ValueError) as error:
        rc = 2
        report.lines.append(str(error))
    return _fate_summary(report, rc)


def _fate_makefiles(tree: Path, head: str) -> dict[str, str]:
    """Map every makefile below tests at head to its text; tests/Makefile includes them all."""
    listing = _git(tree, "ls-tree", "-r", "--name-only", "-z", head, "--", "tests")
    names = [
        path
        for path in listing.split("\0")
        if path.endswith(".mak") or PurePosixPath(path).name == "Makefile"
    ]
    return {name: _git(tree, "show", f"{head}:{name}") for name in names}


def _fate_run_functions(tree: Path, head: str) -> frozenset[str]:
    """Return the functions tests/fate-run.sh defines at head, none when it is absent."""
    if not _git(tree, "ls-tree", "--name-only", head, "--", "tests/fate-run.sh").strip():
        return frozenset()
    return _fate_functions(_git(tree, "show", f"{head}:tests/fate-run.sh"))


def _fate_refs(tree: Path, base: str, head: str) -> Step:
    """Flag added or emptied FATE references whose command can pass after an error."""
    prefix = "tests/ref/fate/"
    # T is a changed file type, such as a symlink replaced by an empty file.
    changed = _changed_paths(tree, base, head, f"{prefix}*", status="AMT")
    empty = []
    for path in changed:
        if _git(tree, "cat-file", "-s", f"{head}:{path}").strip() != "0":
            continue
        # A path already empty at base changed only in mode.
        if _git(tree, "ls-tree", "-l", base, "--", path).split()[3:4] != ["0"]:
            empty.append(path.removeprefix(prefix))
    if not empty:
        return Step("fate-refs", 0, "no empty FATE reference added or changed")
    found = _fate_ref_findings(empty, _fate_makefiles(tree, head), _fate_run_functions(tree, head))
    summary = f"{len(empty)} empty reference(s) checked, {len(found)} finding(s)"
    return Step("fate-refs", int(bool(found)), "\n".join([*found, summary]))


def _fate_not_judged(reason: str, targets: Iterable[str]) -> list[str]:
    """Return one line naming the targets, or none; no name can add a line or an entry."""
    names = [
        shlex.quote(target.encode("unicode_escape").decode("ascii")) for target in sorted(targets)
    ]
    return [f"not judged, {reason}: {', '.join(names)}"] if names else []


def _fate_drop(tree: Path, base: str, head: str) -> Step:
    """Flag changed drop-mode FATE references that never keep a frame after a drop."""
    prefix = "tests/ref/fate/"
    changed = _changed_paths(tree, base, head, f"{prefix}*", status="AM")
    names = [path.removeprefix(prefix) for path in changed]
    targets = [f"fate-{name}" for name in names]
    makefiles = _fate_makefiles(tree, head) if names else {}
    commands = _fate_expanded_commands(_fate_read_files(makefiles), targets)
    drops = _fate_drop_tests(names, commands)
    retyped = _changed_paths(tree, base, head, f"{prefix}*", status="T")
    notes = [
        *_fate_not_judged("no literal CMD read", set(targets) - set(commands)),
        *_fate_not_judged(
            "file type changed", (f"fate-{path.removeprefix(prefix)}" for path in retyped)
        ),
    ]
    if not drops:
        text = "no drop-mode FATE reference added or changed"
        return Step("fate-drop", 0, "\n".join([*notes, text]))
    references = {name: _git(tree, "show", f"{head}:{prefix}{name}") for name in drops}
    found = _fate_drop_findings(references, commands)
    summary = f"{len(drops)} drop-mode reference(s) checked, {len(found)} finding(s)"
    return Step("fate-drop", int(bool(found)), "\n".join([*found, *notes, summary]))


def is_test_path(name: str) -> bool:
    """Return whether a repository path has a tests directory component."""
    return "tests" in PurePosixPath(name).parts


def is_source_path(name: str) -> bool:
    """Return whether a repository path is a non-test library or fftools source."""
    parts = PurePosixPath(name).parts
    return (
        len(parts) > 1
        and name.endswith(SOURCE_SUFFIXES)
        and (parts[0].startswith("lib") or parts[0] == "fftools")
        and not is_test_path(name)
    )


def unquote_git_path(text: str) -> str:
    """Decode a C-style quoted Git path, leaving an unquoted path unchanged."""
    if len(text) < 2 or not (text.startswith('"') and text.endswith('"')):
        return text
    body = text[1:-1]
    decoded = bytearray()
    cursor = 0
    for match in GIT_QUOTED_ESCAPE.finditer(body):
        decoded.extend(body[cursor : match.start()].encode("utf-8", "surrogateescape"))
        code = match[1]
        decoded.append(int(code, 8) if len(code) == 3 else GIT_ESCAPE_BYTES[code])
        cursor = match.end()
    decoded.extend(body[cursor:].encode("utf-8", "surrogateescape"))
    return decoded.decode("utf-8", "surrogateescape")


def _header_path(line: str) -> str:
    """Return the path a --- a/ or +++ b/ file header names, or an empty string."""
    for marker, prefix in (("--- ", "a/"), ("+++ ", "b/")):
        if line.startswith(marker):
            name = unquote_git_path(line[len(marker) :].removesuffix("\t"))
            return name[len(prefix) :] if name.startswith(prefix) else ""
    return ""


def _patch_files(patch: str) -> list[tuple[str, list[str], list[str]]]:
    """Split a unified diff into per-file paths, hunk headers and added lines."""
    entries: list[tuple[str, list[str], list[str]]] = []
    in_header = False
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            entries.append(("", [], []))
            in_header = True
        elif not entries:
            continue
        elif HUNK.match(line):
            in_header = False
            entries[-1][1].append(line)
        elif in_header:
            path = _header_path(line)
            if path:
                _, hunks, added = entries[-1]
                entries[-1] = (path, hunks, added)
        elif line.startswith("+"):
            entries[-1][2].append(line[1:])
    return entries


def _first_function_name(line: str) -> str | None:
    """Find the first function-like identifier beyond C control and operator words."""
    for match in islice(FUNCTION_NAME.finditer(line), MAX_PATHS):
        if match[1] not in C_CONTROL_WORDS:
            return match[1]
    return None


def _hunk_functions(hunks: list[str]) -> list[str]:
    """Extract the first function name after the second @@ of each hunk header."""
    found: list[str] = []
    for line in hunks:
        parts = line.split("@@", 2)
        if len(parts) == 3:
            name = _first_function_name(parts[2])
            if name is not None:
                found.append(name)
    return found


def _function_names_from_added(added: list[str]) -> list[str]:
    """Collect function names introduced on added source lines."""
    found: list[str] = []
    for line in added[:MAX_PATHS]:
        name = _first_function_name(line)
        if name is not None:
            found.append(name)
    return found


def _bounded_key_text(key: str) -> str:
    """Return key text capped for schema diagnostics."""
    if len(key) <= MAX_DIAGNOSTIC_KEY:
        return key
    return f"{key[:MAX_DIAGNOSTIC_KEY]}..."


def reach_names(paths: list[str], patch: str) -> frozenset[str]:
    """Collect reachable source file stems and function names from patches."""
    names: set[str] = set()
    for path in paths:
        if is_source_path(path):
            stem = PurePosixPath(path).stem
            names.update((stem, LAVFI_PREFIX.sub("", stem)))
    for path, hunks, added in _patch_files(patch):
        if is_source_path(path):
            names.update(_hunk_functions(hunks))
            names.update(_function_names_from_added(added))
    return frozenset(names)


def test_words(patch: str, paths: list[str] | None = None) -> frozenset[str]:
    """Collect word tokens from changed test paths and their added lines."""
    words: set[str] = set()
    for path in paths or []:
        if is_test_path(path):
            words.update(WORD.findall(path))
    for path, _, added in _patch_files(patch):
        if is_test_path(path):
            words.update(WORD.findall(path))
            for line in added:
                words.update(WORD.findall(line))
    return frozenset(words)


def fix_word(message: str) -> str | None:
    """Return the first fix or defect word of a commit message outside Signed-off-by lines."""
    match = FIX_MESSAGE.search(_without_signoff(message))
    return match[0] if match else None


class _RevertProofScanLimit(RuntimeError):
    """A bounded history scan exceeded a limit that an explicit proof waiver may cover."""


def _commit_paths(tree: Path, commit: str, *, parent: str | None = None) -> list[str]:
    """Read bounded changed paths, optionally against an explicit stored parent."""
    revisions = [parent, commit] if parent is not None else [commit]
    paths = list(
        filter(
            None,
            _git(
                tree,
                "--no-replace-objects",
                "diff-tree",
                "--root",
                "--no-commit-id",
                "--name-only",
                "--no-renames",
                "-r",
                "-z",
                *revisions,
            ).split("\0"),
        )
    )
    if len(paths) > MAX_PATHS:
        raise _RevertProofScanLimit(
            f"{commit}: commit paths exceed MAX_PATHS={MAX_PATHS}: {len(paths)}"
        )
    return paths


def _stored_commit(tree: Path, commit: str) -> str:
    """Read an unreplaced commit and suppress legacy graft advice."""
    return _git(
        tree,
        "-c",
        "advice.graftFileDeprecated=false",
        "--no-replace-objects",
        "cat-file",
        "commit",
        commit,
    )


def _stored_parents(raw: str) -> list[str]:
    """Read parent IDs from raw commit headers."""
    return re.findall(r"^parent ([0-9a-f]+)$", raw.partition("\n\n")[0], re.MULTILINE)


def _missing_parent_classification_error(commit: str, parent: str) -> str:
    """Build a regression stop when a stored parent object is absent from the clone."""
    return (
        f"{commit}: history is incomplete; parent {parent} is missing; "
        "changed paths cannot be classified without that parent; "
        "fetch missing parents with git fetch --unshallow "
        "or git fetch --deepen=<commits>, or restore parents hidden by grafts/replace refs"
    )


def _regression_commit_paths(tree: Path, commit: str, parents: str) -> list[str]:
    """Classify apparent roots against the stored parent when its object is available."""
    if not parents.strip():
        stored = _stored_parents(_stored_commit(tree, commit))
        if stored:
            parent = stored[0]
            check = _run(
                ["git", "--no-replace-objects", "cat-file", "--batch-check=%(objecttype)"],
                tree,
                data=f"{parent}\n",
            )
            if check.returncode or check.timed_out:
                raise RuntimeError(f"cannot inspect parent {parent}: {check.stdout.strip()}")
            if check.stdout == "commit\n":
                return _commit_paths(tree, commit, parent=parent)
            raise RuntimeError(_missing_parent_classification_error(commit, parent))
    return _commit_paths(tree, commit)


def _commit_history_error(tree: Path, commit: str, parents: str | None = None) -> str | None:
    """Reject hidden ancestry and replaced commit content without signature display noise."""
    raw = _stored_commit(tree, commit)
    stored = _stored_parents(raw)
    if parents is None:
        parents = _git(
            tree,
            "-c",
            "advice.graftFileDeprecated=false",
            "log",
            "--no-show-signature",
            "-1",
            "--format=%P",
            commit,
        ).strip()
    if stored != parents.split():
        return (
            f"{commit}: history is incomplete; fetch missing parents with git fetch --unshallow "
            "or git fetch --deepen=<commits>, or restore parents hidden by grafts/replace refs"
        )
    if raw != _git(tree, "cat-file", "commit", commit):
        return f"{commit}: history content changed by replace refs; restore stored commit content"
    return None


def _skip_commit_history(
    tree: Path, commit: str, parents: str, message: str, history_errors: list[str] | None
) -> bool:
    """Raise for incomplete regression history or collect a revert-proof finding."""
    error = _commit_history_error(tree, commit, parents)
    if error is None:
        return False
    if history_errors is None:
        raise RuntimeError(error)
    subject = message.partition("\n")[0].rstrip("\r")
    history_errors.append(f"{commit[:12]}: {subject}: {error}")
    return True


def _commit_source_patch_args(commit: str, *, root: bool) -> list[str]:
    """Build bounded git diff-tree argv listing one fix commit's source patch."""
    options = ["--no-replace-objects", "diff-tree"]
    if root:
        options.append("--root")
    options.extend(
        [
            "--no-commit-id",
            "-r",
            "-p",
            "-U0",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            commit,
        ]
    )
    return options


def _fix_commits(
    tree: Path,
    base: str,
    head: str,
    *,
    include_merges: bool = False,
    history_errors: list[str] | None = None,
) -> list[tuple[str, str, frozenset[str]]]:
    """Collect stored source fixes and history findings with waivable scan limits."""
    records = list(
        filter(
            None,
            _git(
                tree,
                "-c",
                "advice.graftFileDeprecated=false",
                "log",
                "--no-show-signature",
                "-z",
                "--format=%H%n%P%n%B",
                f"{base}..{head}",
            ).split("\0"),
        )
    )
    if len(records) > MAX_PATHS:
        raise _RevertProofScanLimit(f"commit scan exceeds MAX_PATHS={MAX_PATHS}: {len(records)}")
    fixes: list[tuple[str, str, frozenset[str]]] = []
    for record in records[:MAX_PATHS]:
        commit, _, rest = record.partition("\n")
        parents, _, message = rest.partition("\n")
        subject = message.partition("\n")[0].rstrip("\r")
        if history_errors is not None and _skip_commit_history(
            tree, commit, parents, message, history_errors
        ):
            continue
        if not fix_word(message):
            continue
        if " " in parents.strip():
            if include_merges:
                fixes.append((commit, subject, frozenset()))
            continue
        paths = (
            _regression_commit_paths(tree, commit, parents)
            if history_errors is None
            else _commit_paths(tree, commit)
        )
        if not any(is_source_path(path) for path in paths[:MAX_PATHS]):
            continue
        if history_errors is None:
            _skip_commit_history(tree, commit, parents, message, None)
        patch = _git(tree, *_commit_source_patch_args(commit, root=not parents.strip()))
        fixes.append((commit, subject, reach_names(paths, patch)))
    return fixes


def _no_test_step(fixes: list[tuple[str, str, frozenset[str]]], reason: str) -> Step:
    """Report or waive source fix commits when no test path changed in the range."""
    headed = [f"{commit[:12]}: {subject}" for commit, subject, _ in fixes]
    if reason:
        return Step("regression-test", 0, "\n".join([f"waived: {reason}", *headed]))
    suffix = (
        "fixes C or assembly sources and no test path changed in the range; "
        "add a FATE or unit test, or pass --no-test-reason"
    )
    return Step("regression-test", 1, "\n".join(f"{item}: {suffix}" for item in headed))


def _unreached_test_step(unreached: list[tuple[str, str, frozenset[str]]], reason: str) -> Step:
    """Report or waive changed tests that do not name a source fix file or function."""
    if reason:
        headed = [f"{commit[:12]}: {subject}" for commit, subject, _ in unreached[:MAX_PATHS]]
        return Step("regression-test", 0, "\n".join([f"waived: {reason}", *headed]))
    lines = [
        f"{commit[:12]}: {subject}: test paths changed but none names "
        f"{', '.join(sorted(names))}; name the fixed file or function in a test, "
        "or pass --no-test-reason"
        for commit, subject, names in unreached[:MAX_PATHS]
    ]
    return Step("regression-test", 1, "\n".join(lines))


def _regression_test(tree: Path, base: str, head: str, waiver: str) -> Step:
    """Require changed tests that reach each source fix commit by file or function name."""
    try:
        fixes = _fix_commits(tree, base, head)
    except RuntimeError as error:
        return Step("regression-test", 1, str(error))
    test_paths = [
        name for name in _changed_paths(tree, base, head)[:MAX_PATHS] if is_test_path(name)
    ]
    summary = f"{len(fixes)} fix commit(s), {len(test_paths)} test path(s) changed"
    if not fixes:
        return Step("regression-test", 0, summary)
    reason = waiver.strip()
    if not test_paths:
        return _no_test_step(fixes, reason)
    range_patch = _git(tree, *DIFF_COMMON, "-U0", base, head)
    words = test_words(range_patch, test_paths)
    unreached = [fix for fix in fixes[:MAX_PATHS] if not fix[2] & words]
    if not unreached:
        return Step("regression-test", 0, summary)
    return _unreached_test_step(unreached, reason)


HEX_40_OR_64 = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
MAX_RECORD_BYTES = 64 * 1024 * 1024
REVERT_PROOF_KEYS = frozenset(
    {
        "commit",
        "head",
        "head_tree",
        "command",
        "rc_head",
        "rc_reverted",
        "reverted_paths",
    }
)


def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Build a JSON object dictionary while refusing duplicate keys."""
    if len(pairs) > MAX_JSON_KEYS:
        raise ValueError(f"JSON object keys exceed MAX_JSON_KEYS={MAX_JSON_KEYS}")
    result: dict[str, object] = {}
    for key, value in pairs[:MAX_JSON_KEYS]:
        if key in result:
            raise ValueError(f"duplicate key: {_bounded_key_text(key)}")
        result[key] = value
    return result


def _is_nonempty_str_list(value: object, bound: int) -> bool:
    """Return whether value is a bounded non-empty list of non-empty strings."""
    return (
        isinstance(value, list)
        and 0 < len(value) <= bound
        and all(isinstance(item, str) and bool(item) for item in value[:bound])
    )


def _is_command_list(value: object) -> bool:
    """Accept bounded string arguments, requiring only the executable to be nonempty."""
    return (
        isinstance(value, list)
        and 0 < len(value) <= MAX_COMMAND_ARGS
        and isinstance(value[0], str)
        and bool(value[0])
        and all(isinstance(item, str) and "\0" not in item for item in value[:MAX_COMMAND_ARGS])
    )


def _valid_hex_fields(payload: dict[str, object]) -> str | None:
    """Return the first commit or tree field outside lowercase 40- or 64-hex IDs."""
    for key in ("commit", "head", "head_tree"):
        value = payload[key]
        if not isinstance(value, str) or not HEX_40_OR_64.fullmatch(value):
            return f"wrong value type for {key}"
    return None


def _revert_proof_type_error(payload: dict[str, object]) -> str | None:
    """Return a field type diagnostic for a revert-proof JSON object, or None."""
    hex_error = _valid_hex_fields(payload)
    if hex_error is not None:
        return hex_error
    if not _is_command_list(payload["command"]):
        return "wrong value type for command"
    rc_head = payload["rc_head"]
    if not isinstance(rc_head, int) or isinstance(rc_head, bool):
        return "wrong value type for rc_head"
    rc_reverted = payload["rc_reverted"]
    if isinstance(rc_reverted, bool) or (
        not isinstance(rc_reverted, int) and rc_reverted not in ("timeout", "launch-error")
    ):
        return "wrong value type for rc_reverted"
    paths = payload["reverted_paths"]
    if not _is_nonempty_str_list(paths, MAX_PATHS) or paths != sorted(paths):
        return "wrong value type for reverted_paths"
    return None


def _revert_proof_schema_error(payload: dict[str, object]) -> str | None:
    """Check required keys and field value types of a revert-proof JSON dictionary."""
    missing = sorted(REVERT_PROOF_KEYS - payload.keys())
    if missing:
        return f"missing key: {', '.join(missing)}"
    extra = sorted(payload.keys() - REVERT_PROOF_KEYS)
    if extra:
        sample = ", ".join(_bounded_key_text(key) for key in extra[:EXTRA_KEY_SAMPLE_SIZE])
        return f"extra key: {sample} ({len(extra)} total)"
    return _revert_proof_type_error(payload)


def _read_record_bytes(path: Path) -> bytes:
    """Open without FIFO blocking, require a regular file and always close its descriptor."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | os.O_CLOEXEC
    descriptor = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError("not a regular file")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            return stream.read(MAX_RECORD_BYTES + 1)
    finally:
        os.close(descriptor)


def _read_revert_proof(
    path: Path,
) -> tuple[dict[str, object] | None, str | None, str | None]:
    """Read only bounded regular-file JSON records, then validate their keys and field types."""
    try:
        encoded = _read_record_bytes(path)
        if len(encoded) > MAX_RECORD_BYTES:
            return None, None, f"{path}: record exceeds MAX_RECORD_BYTES={MAX_RECORD_BYTES}"
        payload = json.loads(encoded.decode("utf-8"), object_pairs_hook=_no_duplicate_keys)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        return None, None, f"{path}: not valid JSON"
    except ValueError as error:
        return None, None, f"{path}: {error}"
    if not isinstance(payload, dict):
        return None, None, f"{path}: wrong value type (expected JSON object)"
    raw_commit = payload.get("commit")
    commit = raw_commit if isinstance(raw_commit, str) else None
    schema_error = _revert_proof_schema_error(payload)
    if schema_error is not None:
        return None, commit, f"{path}: {schema_error}"
    return payload, str(payload["commit"]), None


def _record_binding_error(tree: Path, record: dict[str, object]) -> str | None:
    """Require the stored head commit tree and the exact stored fix source path set."""
    head_commit = _run(
        [
            "git",
            "--no-replace-objects",
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"{record['head']}^{{commit}}",
        ],
        tree,
    )
    if head_commit.returncode != 0 or head_commit.timed_out:
        return "head does not resolve to a commit"
    if head_commit.stdout.strip() != record["head"]:
        return "head is not an exact commit id"
    resolved = _run(
        [
            "git",
            "--no-replace-objects",
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"{record['head']}^{{commit}}^{{tree}}",
        ],
        tree,
    )
    if resolved.returncode != 0 or resolved.timed_out:
        return "head does not resolve to a commit"
    if resolved.stdout.strip() != record["head_tree"]:
        return "head commit tree differs from head_tree"
    paths = _commit_paths(tree, str(record["commit"]))
    source_paths = sorted(path for path in paths[:MAX_PATHS] if is_source_path(path))
    if record["reverted_paths"] != source_paths:
        return "reverted_paths differ from fix source paths"
    return None


def _record_verdict(record: dict[str, object], head_tree: str, tree: Path) -> str | None:
    """Return a finding when a validated record does not prove its fix commit at head_tree."""
    if record["head_tree"] != head_tree:
        return (
            f"record for another head tree ({str(record['head_tree'])[:12]}, "
            f"expected {head_tree[:12]}; stale)"
        )
    binding_error = _record_binding_error(tree, record)
    if binding_error is not None:
        return binding_error
    if record["rc_head"] != 0:
        return f"rc_head is {record['rc_head']}, expected 0"
    if record["rc_reverted"] == 0:
        return "rc_reverted is 0 (test passes without the fix)"
    if record["rc_reverted"] in ("timeout", "launch-error"):
        return f"rc_reverted is {record['rc_reverted']} (no verdict)"
    return None


def _load_revert_proofs(
    records: tuple[Path, ...],
    fix_ids: frozenset[str],
    head_tree: str,
    tree: Path,
) -> tuple[dict[str, tuple[list[str], bool]], dict[str, list[str]], list[str]]:
    """Evaluate matching records immediately, retaining only verdicts, pass flags and errors."""
    by_commit: dict[str, tuple[list[str], bool]] = {}
    errors_by_commit: dict[str, list[str]] = {}
    unmatched_errors: list[str] = []
    for path in records[:MAX_PATHS]:
        payload, commit, error = _read_revert_proof(path)
        if payload is not None and commit in fix_ids:
            verdict = _record_verdict(payload, head_tree, tree)
            verdicts, passed = by_commit.get(commit, ([], False))
            if verdict is not None:
                verdicts.append(verdict)
            by_commit[commit] = (verdicts, passed or verdict is None)
        elif error is not None and commit in fix_ids:
            errors_by_commit.setdefault(commit, []).append(error)
        elif error is not None:
            unmatched_errors.append(error)
    return by_commit, errors_by_commit, unmatched_errors


def _commit_revert_findings(
    fix: tuple[str, str, frozenset[str]],
    loaded: tuple[dict[str, tuple[list[str], bool]], dict[str, list[str]], list[str]],
) -> list[str]:
    """Combine retained errors and verdicts, allowing passes to suppress only verdicts."""
    commit, subject, names = fix
    by_commit, errors_by_commit, _ = loaded
    prefix = f"{commit[:12]}: {subject}"
    raw_errors = errors_by_commit.get(commit, [])
    findings = [f"{prefix}: {err}" for err in raw_errors[:MAX_PATHS]]
    if not names:
        findings.append(
            f"{prefix}: merge commit with fix wording cannot be proven by a revert; "
            "put the fix in its own commit, or pass --no-revert-proof-reason"
        )
        return findings
    verdicts, passed = by_commit.get(commit, ([], False))
    if passed:
        return findings
    findings.extend(f"{prefix}: {verdict}" for verdict in verdicts[:MAX_PATHS])
    if not findings:
        findings.append(
            f"{prefix}: no revert-proof record; run scripts/revert_proof.py "
            "and pass --revert-proof, or pass --no-revert-proof-reason"
        )
    return findings


def _revert_proof(
    tree: Path,
    base: str,
    head: str,
    records: tuple[Path, ...] = (),
    waiver: str = "",
) -> Step:
    """Validate records and source fixes, allowing explicit waivers of scan and claim caps."""
    history_errors: list[str] = []
    try:
        fixes = _fix_commits(tree, base, head, include_merges=True, history_errors=history_errors)
    except _RevertProofScanLimit as error:
        return _revert_proof_limit_step(str(error), waiver)
    except RuntimeError as error:
        return Step("revert-proof", 1, str(error))
    summary = f"{len(fixes)} fix commit(s), {len(records)} revert-proof record(s)"
    if not fixes and not history_errors and not records:
        return Step("revert-proof", 0, summary)
    if len(fixes) > MAX_CLAIM_COMMITS:
        cap = f"fix commits exceed MAX_CLAIM_COMMITS={MAX_CLAIM_COMMITS}: {len(fixes)}"
        return _revert_proof_limit_step(cap, waiver)
    return _revert_proof_result(tree, head, (fixes, history_errors), records, waiver)


def _revert_proof_limit_step(diagnostic: str, waiver: str) -> Step:
    """Waive only a scan or claim cap with a nonblank reason and retain its diagnostic."""
    reason = waiver.strip()
    return Step(
        "revert-proof",
        0 if reason else 1,
        f"waived: {reason}\n{diagnostic}" if reason else diagnostic,
    )


def _revert_proof_result(
    tree: Path,
    head: str,
    history: tuple[list[tuple[str, str, frozenset[str]]], list[str]],
    records: tuple[Path, ...],
    waiver: str,
) -> Step:
    """Evaluate records against the stored head tree and collect bounded, waivable findings."""
    fixes, history_errors = history
    summary = f"{len(fixes)} fix commit(s), {len(records)} revert-proof record(s)"
    if len(records) > MAX_PATHS:
        return _revert_proof_limit_step(
            f"revert-proof records exceed MAX_PATHS={MAX_PATHS}: {len(records)}", waiver
        )
    head_tree = _git(
        tree, "--no-replace-objects", "rev-parse", "--verify", f"{head}^{{tree}}"
    ).strip()
    fix_ids = frozenset(commit for commit, _, _ in fixes[:MAX_CLAIM_COMMITS])
    loaded = _load_revert_proofs(tuple(records), fix_ids, head_tree, tree)
    findings: list[str] = [*history_errors, *loaded[2]]
    unproved: list[str] = list(findings)
    for fix in fixes[:MAX_CLAIM_COMMITS]:
        commit, subject, _ = fix
        commit_findings = _commit_revert_findings(fix, loaded)
        if commit_findings:
            findings.extend(commit_findings)
            unproved.append(f"{commit[:12]}: {subject}")
    if not findings:
        return Step("revert-proof", 0, summary)
    reason = waiver.strip()
    if reason:
        return Step("revert-proof", 0, "\n".join([f"waived: {reason}", *unproved]))
    return Step("revert-proof", 1, "\n".join(findings))


def _without_signoff(message: str) -> str:
    """Return a commit message with Signed-off-by trailer lines removed, in any letter case."""
    return "\n".join(
        line for line in message.splitlines() if not line.lower().startswith("signed-off-by:")
    )


def uncited_diagnostic(message: str) -> str | None:
    """Return the first uncited compiler diagnostic flag in a workaround message."""
    text = _without_signoff(message)
    flag = DIAGNOSTIC_FLAG.search(text)
    if flag and WORKAROUND_WORDING.search(text) and not DIAGNOSTIC_CITATION.search(text):
        return flag[0]
    return None


def _diagnostic_citation(tree: Path, base: str, head: str) -> Step:
    """Require diagnostic workaround citations using signature-free commit records."""
    log = _git(tree, "log", "--no-show-signature", "-z", "--format=%H%n%B", f"{base}..{head}")
    findings: list[str] = []
    count = 0
    for record in log.split("\0"):
        if not record:
            continue
        count += 1
        commit, _, message = record.partition("\n")
        flag = uncited_diagnostic(message)
        if flag is not None:
            findings.append(
                f"{commit[:12]}: names {flag} as a workaround "
                "without a bug report URL or Reproducer: line"
            )
    if findings:
        return Step("diagnostic-citation", 1, "\n".join(findings))
    return Step("diagnostic-citation", 0, f"no uncited diagnostic workaround in {count} commits")


def unverified_claim(message: str) -> str | None:
    """Return the first blanket verification claim that is neither negated nor argued."""
    text = _without_signoff(message)
    for match in VERIFICATION_CLAIM.finditer(text):
        if NEGATED_CLAIM.search(text, max(0, match.start() - 24), match.start()):
            continue
        if match[0].lower().endswith("safe") and SAFETY_REASON.match(text, match.end()):
            continue
        return match[0]
    return None


def scope_claim(message: str) -> str | None:
    """Return the first multi-site scope claim in a commit message."""
    match = SCOPE_CLAIM.search(_without_signoff(message))
    return match[0] if match else None


def _error_scope_summary_start(subject: str) -> int:
    """Return the index where the commit subject summary begins after leading prefixes."""
    start = 0
    for _ in range(len(subject)):
        sep = subject.find(": ", start)
        if sep <= start or any(char.isspace() for char in subject[start:sep]):
            break
        start = sep + 2
    return start


def _error_scope_clause_spans(subject: str, summary_start: int) -> list[tuple[int, int]]:
    """Return trimmed (start, end) character spans for each clause in the summary."""
    rest = subject[summary_start:]
    trimmed_start = summary_start + len(rest) - len(rest.lstrip())
    trimmed_end = len(subject.rstrip())
    if trimmed_start >= trimmed_end:
        return []
    spans: list[tuple[int, int]] = []
    cursor = trimmed_start
    for sep in ERROR_SCOPE_CLAUSE_SPLIT.finditer(subject, trimmed_start, trimmed_end):
        clause = subject[cursor : sep.start()].strip()
        if clause:
            start = subject.find(clause, cursor, sep.start())
            spans.append((start, start + len(clause)))
        cursor = sep.end()
    tail = subject[cursor:trimmed_end].strip()
    if tail:
        start = subject.find(tail, cursor, trimmed_end)
        spans.append((start, start + len(tail)))
    return spans


def _clause_noun_matches(after_verb: str, nominal: bool) -> bool:
    """Return whether the post-verb clause text holds an unexcluded error claim noun."""
    if ERROR_CLAUSE_NONCLAIM.search(after_verb):
        return False
    if nominal:
        return ERROR_NOMINAL_NOUN.search(after_verb) is not None
    for noun in ERROR_SCOPE_NOUN.finditer(after_verb):
        if noun[0].lower() == "error" and ERROR_COMPOUND_NOUN.match(after_verb, noun.end()):
            continue
        return True
    return False


def _error_scope_subject_claim(subject: str) -> str | None:
    """Return the subject error-handling claim phrase, or None when absent or excluded."""
    summary_start = _error_scope_summary_start(subject)
    for clause_start, clause_end in _error_scope_clause_spans(subject, summary_start):
        clause = subject[clause_start:clause_end]
        verb = ERROR_SCOPE_VERB.match(clause)
        nominal = False
        if verb is None:
            verb = ERROR_SCOPE_NOMINAL_VERB.match(clause)
            nominal = True
        if verb is None:
            continue
        after_verb = subject[clause_start + verb.end() : clause_end]
        if _clause_noun_matches(after_verb, nominal):
            return clause
    return None


def _period_splits_sentence(text: str, index: int) -> bool:
    """Return whether a dot at index ends a qualification sentence."""
    if (
        index + 1 < len(text)
        and text[index + 1].isdigit()
        and (index == 0 or text[index - 1].isdigit())
    ):
        return False
    if 0 < index < len(text) - 1 and text[index - 1].isalnum() and text[index + 1].isalnum():
        return False
    if index + 1 >= len(text):
        return True
    if not text[index + 1].isspace():
        return False
    return ERROR_ABBREVIATION.search(text, 0, index) is None


def _sentence_breaks_at(text: str, index: int) -> bool:
    """Return whether character index ends a qualification sentence."""
    char = text[index]
    if char in ";?!":
        return index + 1 >= len(text) or text[index + 1].isspace()
    return char == "." and _period_splits_sentence(text, index)


def _skip_whitespace(text: str, start: int) -> int:
    """Return the first non-whitespace index in text at or after start."""
    limit = len(text)
    for _ in range(limit - start):
        if not text[start].isspace():
            break
        start += 1
    return start


def _qualification_sentences(text: str) -> list[str]:
    """Split flattened body text into qualification sentences."""
    parts: list[str] = []
    start = 0
    index = 0
    limit = len(text)
    for _ in range(limit):
        if index >= limit:
            break
        if not _sentence_breaks_at(text, index):
            index += 1
            continue
        part = text[start:index].strip()
        if part:
            parts.append(part)
        start = _skip_whitespace(text, index + 1)
        index = start
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _error_scope_sentence_qualifies(sentence: str) -> bool:
    """Return whether one sentence qualifies an error-handling subject claim."""
    if not ERROR_SCOPE_QUALIFIER_NOUN.search(sentence):
        return False
    if ERROR_SCOPE_EXCLUSION.search(sentence) or ERROR_SCOPE_COMPLETENESS.search(sentence):
        return True
    if not ERROR_SCOPE_CONDITIONAL_EXCLUSION.search(sentence):
        return False
    return bool(
        ERROR_SCOPE_OTHER_MARKER.search(sentence)
        or not ERROR_SCOPE_BEHAVIOUR_NOUNS.isdisjoint(re.findall(r"\w+", sentence.lower()))
    )


def _error_scope_body_lines(lines: list[str]) -> list[str]:
    """Return body lines with quotes, quoted hunk blocks and standard trailers removed."""
    kept: list[str] = []
    in_hunk = False
    for line in lines:
        if in_hunk:
            if not line:
                in_hunk = False
            continue
        if line.startswith(("diff --git ", "@@ ")):
            in_hunk = True
            continue
        if line.startswith(">") or ERROR_BODY_TRAILER.match(line) is not None:
            continue
        kept.append(line)
    return kept


def error_scope_claim(message: str) -> str | None:
    """Return the subject error-handling claim when the body lacks a scope sentence."""
    lines = message.splitlines()
    if not lines:
        return None
    claim = _error_scope_subject_claim(lines[0])
    if claim is None:
        return None
    flattened = " ".join("\n".join(_error_scope_body_lines(lines[1:])).split())
    if not flattened:
        return claim
    for sentence in _qualification_sentences(flattened):
        if _error_scope_sentence_qualifies(sentence):
            return None
    return claim


def speed_claim(message: str) -> str | None:
    """Return the first encode or decode speed claim in a message without an end-to-end figure."""
    text = _without_signoff(message)
    if END_TO_END_MEASURE.search(text):
        return None
    for match in SPEED_CLAIM.finditer(text):
        if not SPEED_NEGATION.search(text, max(0, match.start() - 48), match.start()):
            return match[0]
    return None


def _unverified_findings(commit: str, message: str) -> list[str]:
    """Return the never-waivable claim findings of one commit message."""
    findings: list[str] = []
    blanket = unverified_claim(message)
    if blanket is not None:
        findings.append(
            f'{commit[:12]}: claims "{blanket}"; '
            "name the test command and platform that ran instead"
        )
    speed = speed_claim(message)
    if speed is not None:
        findings.append(
            f'{commit[:12]}: claims "{speed}" without an end-to-end measurement; '
            "name an ffmpeg -benchmark or fps result, or drop the claim"
        )
    error_scope = error_scope_claim(message)
    if error_scope is not None:
        findings.append(
            f'{commit[:12]}: subject claims error handling ("{error_scope}") but no body '
            "sentence names the error paths left outside the change; add one, for example "
            '"... remain outside this change" or "no other error path remains"'
        )
    return findings


def _source_header(line: str, old_source: bool) -> bool:
    """Return whether a +++ header line opens a library or fftools source file."""
    if line == "+++ /dev/null":
        return old_source
    return is_source_path(_header_path(line))


def _hunk_body(line: str, old_left: int, new_left: int) -> tuple[int, int] | None:
    """Return the hunk line counts left after one body line, or None when the hunk ended."""
    tag = line[:1]
    if not (old_left or new_left) or tag not in ("-", "+", " ", "\\"):
        return None
    old_used = tag in ("-", " ") and old_left > 0
    new_used = tag in ("+", " ") and new_left > 0
    return old_left - int(old_used), new_left - int(new_used)


def source_hunks(patch: str) -> int:
    """Count hunks of library or fftools source files, deletions included,
    reading headers only outside hunk bodies.
    """
    count = 0
    in_source = old_source = False
    left = (0, 0)
    for line in patch.splitlines():
        body = _hunk_body(line, *left)
        if body is not None:
            left = body
            continue
        left = (0, 0)
        lengths = HUNK_LENGTHS.match(line)
        if line.startswith("diff --git "):
            in_source = old_source = False
        elif lengths:
            count += int(in_source)
            left = (int(lengths[1] or "1"), int(lengths[2] or "1"))
        elif line.startswith("--- "):
            old_source = is_source_path(_header_path(line))
        elif line.startswith("+++ "):
            in_source = _source_header(line, old_source)
    return count


def _commit_claim_findings(tree: Path, commit: str, message: str) -> tuple[list[str], str | None]:
    """Check one commit's message and rename-aware diff for unverified or
    single-hunk scope claims.
    """
    unverified_findings = _unverified_findings(commit, message)
    scope_finding = None
    scoped = scope_claim(message)
    if scoped is not None:
        patch = _git(
            tree,
            "diff-tree",
            "--no-commit-id",
            "-r",
            "-p",
            "-U0",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "-M",
            commit,
        )
        if source_hunks(patch) == 1:
            scope_finding = (
                f'{commit[:12]}: claims "{scoped}" but changes 1 source hunk; '
                "show each site or pass --claim-reason"
            )
    return unverified_findings, scope_finding


def _claim_scope(tree: Path, base: str, head: str, waiver: str) -> Step:
    """Reject unsupported claims from signature-free records unless scope is waived."""
    log = _git(tree, "log", "--no-show-signature", "-z", "--format=%H%n%B", f"{base}..{head}")
    records = list(filter(None, log.split("\0")))
    if len(records) > MAX_CLAIM_COMMITS:
        raise RuntimeError(f"commits exceed MAX_CLAIM_COMMITS={MAX_CLAIM_COMMITS}: {len(records)}")
    unverified: list[str] = []
    scoped: list[str] = []
    for record in records:
        commit, _, message = record.partition("\n")
        rule_a, rule_b = _commit_claim_findings(tree, commit, message)
        unverified.extend(rule_a)
        if rule_b is not None:
            scoped.append(rule_b)
    if not (unverified or scoped):
        return Step("claim-scope", 0, f"no unsupported claim in {len(records)} commits")
    reason = waiver.strip()
    if scoped and reason:
        lines = [*unverified, f"waived: {reason}", *scoped]
        return Step("claim-scope", int(bool(unverified)), "\n".join(lines))
    return Step("claim-scope", 1, "\n".join([*unverified, *scoped]))


@dataclass(frozen=True)
class DocTerm:
    """A code behaviour whose added description must name one of its cases."""

    name: str
    code: re.Pattern[str]
    wording: re.Pattern[str]
    required: re.Pattern[str]
    advice: str


DOC_TERMS = (
    DocTerm(
        "non-RGB input",
        re.compile(
            r"!=\s*\w*COLOR_RGB\b|\b\w*COLOR_RGB\s*!="
            r"|!\s*\(\s*[\w.>-]+flags\s*&\s*AV_PIX_FMT_FLAG_RGB\s*\)"
            r"|!\s*\(\s*AV_PIX_FMT_FLAG_RGB\s*&\s*[\w.>-]+flags\s*\)"
        ),
        re.compile(r"\bYUV\b", re.IGNORECASE),
        re.compile(r"\bnon-RGB\b|\bgr[ae]y\b", re.IGNORECASE),
        "the code takes every non-RGB input, gray included; say non-RGB or name gray",
    ),
    DocTerm(
        "unspecified range",
        re.compile(
            r"\b(?:color|pixel)_range\s*[!=]=|[!=]=\s*[\w.>-]*\b(?:color|pixel)_range\b"
            r"|\bAVCOL_RANGE_\w+\s*[!=]=|[!=]=\s*AVCOL_RANGE_\w+"
        ),
        re.compile(r"\brange(?:in)?\b", re.IGNORECASE),
        re.compile(r"\b(?:unspecified|unknown|untagged)\b", re.IGNORECASE),
        "the code compares a colour range; say how an unspecified range is treated",
    ),
)


TEXI_INLINE = frozenset((
    "abbr", "acronym", "b", "code", "command", "dfn", "dots", "email", "emph", "env",
    "file", "i", "kbd", "key", "math", "option", "pxref", "r", "ref", "samp", "sc",
    "strong", "t", "tie", "uref", "url", "var", "verb", "w", "xref",
))  # fmt: skip
TEXI_FILLED = frozenset((
    "enumerate", "ftable", "ifclear", "ifhtml", "ifinfo", "ifnothtml", "ifnotinfo",
    "ifnottex", "ifset", "iftex", "itemize", "quotation", "table", "vtable",
))  # fmt: skip
TEXI_COMMAND = re.compile(r"@([A-Za-z]+)")
TEXI_END = re.compile(r"@end\s+([A-Za-z]+)\s*$")
# Raw block commands of texi2any 7.3 (Texinfo/Commands.pm, class 'raw'). Inside one,
# only a nested opener that its pattern matches and an @end naming the innermost raw
# block count (ParserNonXS.pm _process_raw_block_contents and
# _process_macro_block_contents); every other line is literal text.
TEXI_MACROS = re.compile(r"\s*@((?:line|r)?macro)(?:\s|$)")
TEXI_RAW = {
    "ignore": re.compile(r"\s*@(ignore)(?:@|\s|$)"),
    "linemacro": TEXI_MACROS,
    "macro": TEXI_MACROS,
    "rmacro": TEXI_MACROS,
    "verbatim": re.compile(r"\s*@(verbatim)(?:@|\s|$)"),
}
TEXI_RAW_END = re.compile(r"\s*@end\s+([A-Za-z][\w-]*)")
TEXI_FIRST_WORD = re.compile(r"@[A-Za-z]+\{[^}]*\}\S*|\S+")
WRAP_MIN_NEIGHBOUR = 50
SENTENCE_END = re.compile(r"(?:[.:;!?]|@\*)\s*$")
TEXI_ANCHOR = re.compile(r"(?<!@)((?:@@)*)@anchor\{([^}]+)\}")
TEXI_SECTION = re.compile(r"@section\s+(.+?)\s*$")
TEXI_CHAPTER = re.compile(
    r"@(?:chapter|unnumbered|appendix|top|part|majorheading|chapheading|centerchap)\b"
)
TEXI_ITEM = re.compile(r"@itemx?\b")
TEXI_ANCHOR_METADATA = re.compile(r"@(?:(?:anchor\{[^}]+\}\s*)+$|(?:[cfkptv]|op)index(?:\s|$))")
TEXI_ITEM_END = re.compile(r"@(?:itemx?|end|section|subsection|chapter|anchor)\b")
TEXI_ITEM_BLOCKS = (
    "example",
    "smallexample",
    "verbatim",
    "display",
    "format",
    "quotation",
    "cartouche",
    "itemize",
    "enumerate",
    "table",
    "ftable",
    "vtable",
    "multitable",
)
TEXI_REF = re.compile(r"(?<!@)(?:@@)*(?P<reference>@(?:ref|xref|pxref)\{)")
TEXI_COMMENT = re.compile(r"(?<!@)(?:@@)*(?P<comment>@(?:c|comment))(?=\s|$)")
DEFER_WORDING = re.compile(
    r"\b(?:(?:described|documented|defined|specified|explained)\s+(?:for|in|under|by|with)"
    r"|(?:same|identical)\s+(?:format|syntax)\s+as)\b(?:(?![.!?]\s)[^;])*$",
    re.IGNORECASE,
)
ANCHOR_ITEM_LIMIT = 400
REFERENCE_CONTEXT_LINES = 6
REFERENCE_LOOKAHEAD_LINES = 3


def is_doc_path(name: str) -> bool:
    """Return whether a repository path is a Texinfo file under doc/."""
    parts = PurePosixPath(name).parts
    return len(parts) > 1 and parts[0] == "doc" and name.endswith(".texi")


OPTION_WINDOW = 3
AVOPTION_HELP = r'(?:(?:"(?:[^"\\]|\\.)*"\s*)+|NULL\s*)'
AVOPTION_FIELD = (
    r"(?:OFFSET\s*\(\s*(\w+(?:\[[^\]]*\])?)\s*\)|"
    r"offsetof\s*\(\s*\w+\s*,\s*(\w+(?:\[[^\]]*\])?)\s*\))"
)
AVOPTION_ENTRY = re.compile(rf"\{{\s*\"([^\"]+)\"\s*,\s*{AVOPTION_HELP}\s*,\s*{AVOPTION_FIELD}")
AVOPTION_TABLE_HEAD = re.compile(r"\bAVOption\s+[A-Za-z_]\w*\s*\[\s*[^\]\n]*\s*\]\s*=\s*\{")
FIELD_ASSIGN_TARGET = re.compile(
    r"(?P<member>->\s*\w+)"
    r"(?P<subscript>\[(?:[^\[\]]|\[[^\[\]]*\])*\])?"
    r"(?P<operator>\s*(?:=(?!=)|\+=|-=|\*=|/=|%=|&=|\|=|\^=|<<=|>>=))"
)
CONDITION_HEAD = re.compile(r"\b(?:if|while)\s*\(")
TEXI_ITEM_HEAD = re.compile(r"^@itemx?\s+(\S+)")
TEXI_ENTRY_TABLES = frozenset(("ftable", "table", "vtable"))
OPTION_TEST_MARKERS = ("if (", "while (", "&&", "||", "?")
OUTSIDE_TEST_MARKERS = ("&&", "||", "?")
SpanList = tuple[tuple[int, int], ...] | list[tuple[int, int]]


def _avoption_parse_source(raw: str) -> str:
    """Return source with C comments blanked for AVOption table parsing."""

    def blank_comment(match: re.Match[str]) -> str:
        piece = match[0]
        if piece.startswith("/*") or piece.startswith("//"):
            return re.sub(r"[^\n]", " ", piece)
        return piece

    return C_NONCODE.sub(blank_comment, raw)


def _avoption_entries_map(chunk: str) -> dict[str, list[str]]:
    """Map each AVOption OFFSET field in one source slice to its option names."""
    mapping: dict[str, list[str]] = {}
    for match in AVOPTION_ENTRY.finditer(chunk):
        name = match[1]
        field = match[2] or match[3]
        if field:
            names = mapping.setdefault(field, [])
            if name not in names:
                names.append(name)
    return mapping


def avoption_tables(raw: str) -> list[dict[str, list[str]]]:
    """Return one field-to-option-names map per AVOption table in source order."""
    source = _avoption_parse_source(raw)
    headers = list(AVOPTION_TABLE_HEAD.finditer(source))
    if not headers:
        only = _avoption_entries_map(source)
        return [only] if only else []
    tables: list[dict[str, list[str]]] = []
    leading = _avoption_entries_map(source[: headers[0].start()])
    if leading:
        tables.append(leading)
    for index, header in enumerate(headers):
        end = headers[index + 1].start() if index + 1 < len(headers) else len(source)
        tables.append(_avoption_entries_map(source[header.end() : end]))
    return tables


def avoption_field_map(raw: str) -> dict[str, list[str]]:
    """Map each AVOption OFFSET field to its public option names in table order."""
    merged: dict[str, list[str]] = {}
    for table in avoption_tables(raw):
        for option_field, names in table.items():
            target = merged.setdefault(option_field, [])
            for name in names:
                if name not in target:
                    target.append(name)
    return merged


def _condition_spans(code_lines: list[str]) -> dict[int, list[tuple[int, int]]]:
    """Map 1-based line numbers to half-open character spans in if or while conditions."""
    spans: dict[int, list[tuple[int, int]]] = {}
    depth = 0
    for number, line in enumerate(code_lines, 1):
        line_spans: list[tuple[int, int]] = []
        pos = 0
        span_start = 0
        while pos < len(line):
            if depth == 0:
                match = CONDITION_HEAD.search(line, pos)
                if match is None:
                    break
                depth = 1
                pos = match.end()
                span_start = pos
                continue
            if line[pos] == "(":
                depth += 1
            elif line[pos] == ")":
                depth -= 1
                if depth == 0:
                    line_spans.append((span_start, pos))
            pos += 1
        if depth > 0:
            line_spans.append((span_start, len(line)))
        if line_spans:
            spans[number] = line_spans
    return spans


def _outside_spans(line: str, spans: SpanList) -> str:
    """Return space-joined slices of line outside sorted half-open spans."""
    parts: list[str] = []
    cursor = 0
    for start, end in spans:
        parts.append(line[cursor:start])
        cursor = end
    parts.append(line[cursor:])
    return " ".join(parts)


def _texi_comment_command_at(line: str, at: int) -> int | None:
    """Return the index of a Texinfo @c or @comment command, or None."""
    if line.startswith("@comment", at):
        tail = at + 8
        if tail == len(line) or line[tail] in " \t":
            return at
        return None
    if line.startswith("@c", at):
        tail = at + 2
        if tail == len(line) or line[tail] in " \t":
            return at
        return None
    return None


def _texi_verb_end(line: str, at: int) -> int | None:
    """Return the index after @verb text at an index, the line end if unclosed, else None."""
    if not line.startswith("@verb{", at):
        return None
    if at + 6 >= len(line):
        return len(line)
    close = line.find(line[at + 6] + "}", at + 7)
    return len(line) if close < 0 else close + 2


def _texi_strip_comments_line(line: str) -> str:
    """Return one Texinfo line with @c and @comment suffix text removed."""
    index = 0
    limit = len(line)
    for _ in range(limit):
        if index >= limit:
            break
        if line[index] != "@":
            index += 1
            continue
        if index + 1 < limit and line[index + 1] == "@":
            index += 2
            continue
        verb_end = _texi_verb_end(line, index)
        if verb_end is not None:
            index = verb_end
            continue
        command = _texi_comment_command_at(line, index)
        if command is not None:
            return line[:command].rstrip()
        index += 1
    return line


def _texi_strip_step(line: str, stack: list[str]) -> str | None:
    """Return one line as texi_strip_comments keeps it, or None when the line is dropped."""
    if stack:
        top = stack[-1]
        _texi_raw_line(line, stack)
    elif (command := TEXI_COMMAND.match(line)) and command[1] in TEXI_RAW:
        top = command[1]
        stack.append(top)
    else:
        return _texi_strip_comments_line(line)
    if top == "ignore":
        return None
    if top == "verbatim":
        return line
    return _texi_strip_comments_line(line)


def texi_strip_comments(text: str) -> str:
    """Strip @c and @comment text, drop @ignore blocks, keep @verbatim and @verb literal."""
    stack: list[str] = []
    kept: list[str] = []
    for line in text.split("\n"):
        stripped = _texi_strip_step(line, stack)
        if stripped is not None:
            kept.append(stripped)
    return "\n".join(kept)


def _blank_assignment_target(match: re.Match[str]) -> str:
    """Blank the member and operator of an assignment target, keeping any subscript."""
    member = re.sub(r"[^\n]", " ", match["member"])
    subscript = match["subscript"] or ""
    operator = re.sub(r"[^\n]", " ", match["operator"])
    return f"{member}{subscript}{operator}"


def _text_without_assignment_targets(text: str) -> str:
    """Return text with structure-member assignment targets replaced by blanks."""
    return FIELD_ASSIGN_TARGET.sub(_blank_assignment_target, text)


def _lines_without_assignment_targets(code_lines: list[str]) -> list[str]:
    """Return the code lines with assignment targets blanked even when the operator is later."""
    if not code_lines:
        return []
    return FIELD_ASSIGN_TARGET.sub(_blank_assignment_target, "\n".join(code_lines)).split("\n")


def _option_fields_tested(
    line: str,
    fields: frozenset[str],
    *,
    spans: SpanList = (),
) -> frozenset[str]:
    """Return option structure fields tested on one blanked source line."""
    if spans:
        targets = [_text_without_assignment_targets(line[start:end]) for start, end in spans]
        outside = _outside_spans(line, spans)
        if any(marker in outside for marker in OUTSIDE_TEST_MARKERS):
            targets.append(_text_without_assignment_targets(outside))
    elif any(marker in line for marker in OPTION_TEST_MARKERS):
        targets = [_text_without_assignment_targets(line)]
    else:
        return frozenset()
    found: set[str] = set()
    for option_field in fields:
        pattern = rf"->\s*{re.escape(option_field)}(?!\w)"
        if any(re.search(pattern, part) for part in targets):
            found.add(option_field)
    return frozenset(found)


def texi_option_name(token: str) -> str:
    """Strip @option or @var from the first word of a Texinfo item line."""
    if token.startswith("@option{") and token.endswith("}"):
        return token[8:-1]
    if token.startswith("@var{") and token.endswith("}"):
        return token[5:-1]
    return token


def _is_texi_entry_head(stack: list[str], has_open_entry: bool, entry_depth: int) -> bool:
    """Return whether an @item or @itemx line at stack is a table entry head."""
    if not stack:
        return True
    if stack[-1] not in TEXI_ENTRY_TABLES:
        return False
    return not (has_open_entry and len(stack) > entry_depth)


def _append_texi_entry(
    entries: list[tuple[int, int, str, str]],
    lines: list[str],
    start: int,
    end: int,
    names: list[str],
) -> None:
    """Append one 1-based range, name and text tuple per heading in an entry group."""
    text = "\n".join(lines[start:end])
    for name in names:
        entries.append((start + 1, end, name, text))


def texi_entry_ranges(lines: list[str]) -> list[tuple[int, int, str, str]]:
    """Return 1-based line ranges, option names and text for each @item entry."""
    blocks = _texi_blocks(lines)
    stack: list[str] = []
    entries: list[tuple[int, int, str, str]] = []
    names: list[str] = []
    start = 0
    entry_depth = 0
    in_headings = False
    for index, line in enumerate(lines):
        depth_before = len(stack)
        kind = _texi_block_step(line, blocks, stack)
        if kind == "end" and names and (len(stack) < entry_depth or depth_before == 0):
            _append_texi_entry(entries, lines, start, index, names)
            names = []
        if kind is not None:
            in_headings = False
            continue
        match = TEXI_ITEM_HEAD.match(line)
        if not match or not _is_texi_entry_head(stack, bool(names), entry_depth):
            in_headings = False
            continue
        name = texi_option_name(match[1])
        if names and in_headings and line.startswith("@itemx"):
            names.append(name)
            continue
        if names:
            _append_texi_entry(entries, lines, start, index, names)
        names = [name]
        start = index
        entry_depth = len(stack)
        in_headings = True
    if names:
        _append_texi_entry(entries, lines, start, len(lines), names)
    return entries


def option_named_in_text(name: str, text: str) -> bool:
    """Return whether an option name appears in Texinfo text."""
    body = "[_\\- ]".join(re.escape(part) for part in name.split("_"))
    return re.search(rf"(?<![\w-]){body}(?![\w-])", text) is not None


def _doc_entries_with_additions(tree: Path, head: str, range_patch: str) -> dict[str, list[str]]:
    """Map option names to changed entry texts in document order."""
    entries: dict[str, list[str]] = {}
    for path, hunks, _added in _patch_files(range_patch):
        if not is_doc_path(path):
            continue
        added = _added_lines("\n".join(hunks))
        if not added:
            continue
        lines = _git(tree, "show", f"{head}:{path}").split("\n")
        for start, end, name, text in texi_entry_ranges(lines):
            if any(start <= number <= end for number in added):
                entries.setdefault(name, []).append(text)
    return entries


def _option_pairs_between(
    tested: frozenset[str], nearby: frozenset[str], field_map: dict[str, list[str]]
) -> list[tuple[str, str]]:
    """Return option name pairs between two tested field sets in one source file."""
    pairs: list[tuple[str, str]] = []
    for field_a in tested:
        for option_a in field_map[field_a]:
            for field_b in nearby:
                if field_a == field_b:
                    continue
                for option_b in field_map[field_b]:
                    pairs.append((option_a, option_b))
    return pairs


def _interplay_pairs_for_line(
    number: int,
    tested: frozenset[str],
    code_lines: list[str],
    tables: list[dict[str, list[str]]],
    cond_spans: dict[int, list[tuple[int, int]]],
) -> list[tuple[int, str, str]]:
    """List option name pairs one added line triggers within OPTION_WINDOW."""
    fields = frozenset(option_field for table in tables for option_field in table)
    low = max(1, number - OPTION_WINDOW)
    high = min(len(code_lines), number + OPTION_WINDOW)
    raw: list[tuple[int, str, str]] = []
    for other in range(low, high + 1):
        nearby = _option_fields_tested(
            code_lines[other - 1],
            fields,
            spans=cond_spans.get(other, ()),
        )
        for table in tables:
            table_fields = frozenset(table)
            pairs = _option_pairs_between(tested & table_fields, nearby & table_fields, table)
            for option_a, option_b in pairs:
                raw.append((number, option_a, option_b))
    return raw


def _neighbour_alias_group_for_pair(
    tables: list[dict[str, list[str]]],
    option_a: str,
    option_b: str,
) -> frozenset[str]:
    """Union neighbour-field aliases from tables holding both options on different fields."""
    group: set[str] = {option_b}
    for table in tables:
        field_a = None
        field_b = None
        for option_field, names in table.items():
            if option_a in names:
                field_a = option_field
            if option_b in names:
                field_b = option_field
        if field_a is None or field_b is None or field_a == field_b:
            continue
        group.update(table.get(field_b, ()))
    return frozenset(group)


def _dedupe_interplay_pairs(
    raw: list[tuple[int, str, str]],
) -> list[tuple[int, str, str]]:
    """Keep the first added line for each option name pair in one source file."""
    seen: dict[tuple[str, str], int] = {}
    for number, option_a, option_b in raw:
        key = (option_a, option_b)
        if key not in seen or number < seen[key]:
            seen[key] = number
    return [(seen[key], key[0], key[1]) for key in seen]


def _interplay_pairs(
    code_lines: list[str], added: set[int], tables: list[dict[str, list[str]]]
) -> list[tuple[int, str, str]]:
    """List unique option name pairs from added lines tested within OPTION_WINDOW."""
    fields = frozenset(option_field for table in tables for option_field in table)
    cond_spans = _condition_spans(code_lines)
    test_lines = _lines_without_assignment_targets(code_lines)
    raw: list[tuple[int, str, str]] = []
    for number in sorted(added):
        if number > len(code_lines):
            continue
        tested = _option_fields_tested(
            test_lines[number - 1],
            fields,
            spans=cond_spans.get(number, ()),
        )
        if not tested:
            continue
        raw.extend(_interplay_pairs_for_line(number, tested, test_lines, tables, cond_spans))
    return _dedupe_interplay_pairs(raw)


def _interplay_findings_one_path(
    tree: Path,
    head: str,
    path: str,
    hunks: list[str],
    doc_entries: dict[str, list[str]],
) -> list[str]:
    """Return option-interplay doc-terms findings for one changed source file."""
    added = _added_lines("\n".join(hunks))
    if not added:
        return []
    raw = _git(tree, "show", f"{head}:{path}")
    tables = avoption_tables(raw)
    if not any(tables):
        return []
    raw_lines = raw.split("\n")
    code_lines = _code_lines(raw)
    findings: list[str] = []
    for number, option_a, option_b in _interplay_pairs(code_lines, added, tables):
        entry_texts = doc_entries.get(option_a)
        if entry_texts is None:
            continue
        group = _neighbour_alias_group_for_pair(tables, option_a, option_b)
        stripped = [texi_strip_comments(text) for text in entry_texts]
        if all(any(option_named_in_text(alias, text) for alias in group) for text in stripped):
            continue
        snippet = raw_lines[number - 1].strip()
        findings.append(
            f'option interplay: added code tests {option_a} near {option_b} in "{snippet}"; '
            f"the {option_a} docs never name {option_b}; say how {option_b} changes {option_a}"
        )
    return findings


def option_interplay_findings(
    tree: Path, head: str, range_patch: str, doc_entries: dict[str, list[str]]
) -> list[str]:
    """Return doc-terms findings for coupled AVOption tests and under-documented entries."""
    findings: list[str] = []
    for path, hunks, _added in _patch_files(range_patch):
        if not is_source_path(path):
            continue
        findings.extend(_interplay_findings_one_path(tree, head, path, hunks, doc_entries))
    return findings


def doc_term_findings(code: str, docs: str) -> list[str]:
    """Return a finding per doc term the added code shows and the added docs omit."""
    findings: list[str] = []
    for term in DOC_TERMS:
        behaviour = term.code.search(code)
        wording = term.wording.search(docs)
        if behaviour and wording and not term.required.search(docs):
            findings.append(
                f'{term.name}: added code has "{behaviour[0].strip()}" and added docs say '
                f'"{wording[0]}"; {term.advice}'
            )
    return findings


def _added_code(tree: Path, head: str, path: str, hunks: list[str]) -> list[str]:
    """Return the added lines of a head source file with comments and literals blanked."""
    numbers = _added_lines("\n".join(hunks))
    if not numbers:
        return []
    code = _code_lines(_git(tree, "show", f"{head}:{path}"))
    return [code[number - 1] for number in sorted(numbers) if number <= len(code)]


def _doc_terms(tree: Path, base: str, head: str, waiver: str) -> Step:
    """Require added docs to name the cases that the added code covers."""
    range_patch = _git(tree, *DIFF_COMMON, "-U0", base, head)
    code: list[str] = []
    docs: list[str] = []
    for path, hunks, added in _patch_files(range_patch):
        if is_source_path(path):
            code.extend(_added_code(tree, head, path, hunks))
        elif is_doc_path(path):
            docs.extend(added)
    doc_entries = _doc_entries_with_additions(tree, head, range_patch)
    findings = doc_term_findings("\n".join(code), "\n".join(docs))
    findings.extend(option_interplay_findings(tree, head, range_patch, doc_entries))
    return _waivable_step(
        "doc-terms",
        findings,
        waiver,
        f"no omitted doc term in {len(docs)} added doc line(s)",
        "name the case in the docs, or pass --doc-reason",
    )


def _waivable_step(name: str, findings: list[str], waiver: str, clean: str, advice: str) -> Step:
    """Pass without findings, pass and list them under a non-blank waiver, else fail with advice."""
    if not findings:
        return Step(name, 0, clean)
    reason = waiver.strip()
    if reason:
        return Step(name, 0, "\n".join([f"waived: {reason}", *findings]))
    return Step(name, 1, "\n".join([*findings, advice]))


def _texi_raw_line(line: str, stack: list[str]) -> None:
    """Track one line inside the raw block on top of the stack the way texi2any reads it."""
    nested = TEXI_RAW[stack[-1]].match(line)
    end = TEXI_RAW_END.match(line)
    if nested:
        stack.append(nested[1])
    elif end and end[1] == stack[-1]:
        stack.pop()


def _texi_block_step(line: str, blocks: frozenset[str], stack: list[str]) -> str | None:
    """Update open Texinfo blocks for one line and return the transition kind, or None."""
    if stack and stack[-1] in TEXI_RAW:
        _texi_raw_line(line, stack)
        return "raw"
    if end := TEXI_END.match(line):
        if end[1] in stack:
            del stack[len(stack) - 1 - stack[::-1].index(end[1]) :]
        return "end"
    if (command := TEXI_COMMAND.match(line)) and command[1] in blocks:
        stack.append(command[1])
        return "open"
    return None


def _texi_prose_line(line: str, blocks: frozenset[str], stack: list[str]) -> bool:
    """Track the open Texinfo blocks for one line and return whether it is filled prose."""
    if _texi_block_step(line, blocks, stack) is not None:
        return False
    command = TEXI_COMMAND.match(line)
    if command and not (command[1] in TEXI_INLINE and line[command.end() :].startswith("{")):
        return False
    return bool(line.strip()) and all(name in TEXI_FILLED for name in stack)


def _texi_blocks(lines: list[str]) -> frozenset[str]:
    """Collect Texinfo block names from TEXI_RAW and @end lines read outside raw blocks."""
    blocks = set(TEXI_RAW)
    stack: list[str] = []
    for line in lines:
        if stack:
            _texi_raw_line(line, stack)
        elif end := TEXI_END.match(line):
            blocks.add(end[1])
        elif (command := TEXI_COMMAND.match(line)) and command[1] in TEXI_RAW:
            stack.append(command[1])
    return frozenset(blocks)


def texi_prose(lines: list[str]) -> list[bool]:
    """Flag each Texinfo line that is filled prose, outside every block not in TEXI_FILLED.

    Block names come from @end lines read outside raw blocks; a raw block in TEXI_RAW
    always opens.
    """
    blocks = _texi_blocks(lines)
    stack: list[str] = []
    return [_texi_prose_line(line, blocks, stack) for line in lines]


def _unfilled(before: str, line: str, after: str) -> bool:
    """Return whether a prose line ends under half its neighbours' width with room for a word."""
    column = min(len(before), len(after))
    return (
        column >= WRAP_MIN_NEIGHBOUR
        and not SENTENCE_END.search(line)
        and 2 * len(line) < column
        and len(line) + 1 + len(TEXI_FIRST_WORD.findall(after)[0]) <= len(before)
    )


def wrap_findings(path: str, lines: list[str], added: set[int]) -> list[str]:
    """Return a finding per added prose line that breaks a filled paragraph early."""
    prose = texi_prose(lines)
    findings: list[str] = []
    for number in sorted(added):
        index = number - 1
        if not (0 < index < len(lines) - 1 and all(prose[index - 1 : index + 2])):
            continue
        before, line, after = (lines[at].rstrip() for at in (index - 1, index, index + 1))
        if _unfilled(before, line, after):
            findings.append(
                f'{path}:{number}: "{line.strip()}" ends a filled paragraph line early '
                f"({len(line)} of {len(before)} columns) and the next word fits on it"
            )
    return findings


def texi_sections(lines: list[str]) -> list[str]:
    """Return each line's @section title, cleared by headings at chapter level or above."""
    current = ""
    titles: list[str] = []
    for line in lines:
        match = TEXI_SECTION.match(line)
        if match:
            current = match[1]
        elif TEXI_CHAPTER.match(line):
            current = ""
        titles.append(current)
    return titles


def configure_libraries(configure: str) -> frozenset[str]:
    """Read lowercase library names from configure's nine library lists, skipping variables."""
    blocks = (
        "EXTERNAL_AUTODETECT_LIBRARY_LIST",
        "EXTERNAL_LIBRARY_GPL_LIST",
        "EXTERNAL_LIBRARY_NONFREE_LIST",
        "EXTERNAL_LIBRARY_VERSION3_LIST",
        "EXTERNAL_LIBRARY_GPLV3_LIST",
        "EXTERNAL_LIBRARY_LIST",
        "HWACCEL_AUTODETECT_LIBRARY_LIST",
        "HWACCEL_LIBRARY_NONFREE_LIST",
        "HWACCEL_LIBRARY_LIST",
    )
    starts = {f'{name}="' for name in blocks}
    names: set[str] = set()
    active = False
    for line in configure.splitlines():
        if line in starts:
            active = True
        elif line.strip() == '"':
            active = False
        elif active:
            names.update(word.lower() for word in line.split() if not word.startswith("$"))
    return frozenset(names)


def section_names(title: str, libraries: frozenset[str]) -> frozenset[str]:
    """Return configure-listed heading words and long dash prefixes with original spelling.
    A listed name that is also an ordinary word (metal) counts; an unlisted name (QSV)
    does not.
    """
    words = [word.strip("-") for word in re.split(r"[^A-Za-z0-9_+-]+", title)]
    return frozenset(
        name
        for word in words
        for name in (word, word.split("-")[0])
        if len(name) > 2 and name.lower() in libraries
    )


def _anchor_boundary(line: str, stack: list[str]) -> bool:
    """Stop at unmatched ends or peer boundaries hidden only by conditional blocks."""
    if stack and stack[-1] in TEXI_RAW:
        return False
    end = TEXI_END.match(line)
    if end:
        return end[1] not in stack
    return all(name.startswith("if") for name in stack) and bool(TEXI_ITEM_END.match(line))


def _anchor_body(lines: list[str], anchors: frozenset[int] = frozenset()) -> list[str]:
    """Collect a bounded item body, stripping same-item anchors until a peer boundary."""
    blocks = _texi_blocks(lines) | frozenset(TEXI_ITEM_BLOCKS)
    body: list[str] = []
    stack: list[str] = []
    for index, line in enumerate(lines[:ANCHOR_ITEM_LIMIT]):
        cleaned = TEXI_ANCHOR.sub(r"\1", line) if index in anchors else line
        if index in anchors and not cleaned.strip():
            continue
        if _anchor_boundary(cleaned, stack):
            break
        _texi_prose_line(cleaned, blocks, stack)
        body.append(cleaned)
    return body


def _anchor_next_line(lines: list[str], start: int) -> int | None:
    """Find the next nonblank line excluding anchors and index entries within the bound."""
    for index in range(start + 1, min(len(lines), start + 1 + ANCHOR_ITEM_LIMIT)):
        if lines[index].strip() and not TEXI_ANCHOR_METADATA.match(lines[index]):
            return index
    return None


def _anchor_item(
    lines: list[str],
    start: int,
    item: int | None = None,
    same: frozenset[int] = frozenset(),
) -> list[str]:
    """Read the indexed item, preserving anchor-before-item bounds and skipping aliases."""
    owner = None if item is not None and item > start else item
    next_line = _anchor_next_line(lines, start) if owner is None else owner
    if next_line is None:
        return []
    first = next_line + 1 if TEXI_ITEM.match(lines[next_line]) else start + 1
    index = first
    stop = (start if owner is None else owner) + 1 + ANCHOR_ITEM_LIMIT
    for index in range(first, min(len(lines), stop)):
        if not re.match(r"@itemx\b", lines[index]):
            break
    offsets = same or (frozenset({start}) if owner is not None else frozenset())
    return _anchor_body(
        lines[index : index + ANCHOR_ITEM_LIMIT],
        frozenset(at - index for at in offsets if at >= index),
    )


def _texi_ref_arguments(text: str) -> tuple[list[str], bool]:
    """Split complete or started reference arguments and report a matching closing brace."""
    parts: list[str] = []
    start, depth, escaped = 0, 0, False
    for index, char in enumerate(text):
        if escaped:
            escaped = False
            continue
        if char == "@":
            escaped = True
        elif char == "{":
            depth += 1
        elif char == "}" and depth:
            depth -= 1
        elif char == "}":
            return [*parts, text[start:index].strip()], True
        elif char == "," and depth == 0:
            parts.append(text[start:index].strip())
            start = index + 1
    return [*parts, text[start:].strip()], False


def _reference_context(lines: list[str], index: int, comments: set[int]) -> str:
    """Join bounded physical lines across comments, stopping at paragraphs and blocks."""
    before: list[str] = []
    for at in range(index - 1, max(-1, index - 1 - REFERENCE_CONTEXT_LINES), -1):
        if at in comments:
            continue
        line = lines[at].strip()
        if not line:
            break
        command = TEXI_COMMAND.match(line)
        if command and not (command[1] in TEXI_INLINE and line[command.end() :].startswith("{")):
            break
        before.append(line)
    return " ".join(reversed(before))


def _texi_verb_spans(line: str) -> list[tuple[int, int]]:
    """Return half-open spans of unescaped @verb commands on one line."""
    spans: list[tuple[int, int]] = []
    index, limit = 0, len(line)
    for _ in range(limit):
        if index >= limit:
            break
        if line[index] != "@":
            index += 1
        elif line.startswith("@@", index):
            index += 2
        elif (verb_end := _texi_verb_end(line, index)) is not None:
            spans.append((index, verb_end))
            index = verb_end
        else:
            index += 1
    return spans


def _in_spans(at: int, spans: list[tuple[int, int]]) -> bool:
    """Return whether index at falls within any half-open span."""
    return any(start <= at < end for start, end in spans)


def _reference_lines(lines: list[str]) -> tuple[list[str], set[int]]:
    """Blank raw blocks and split comments outside @verb, marking comment-only lines."""
    visible: list[str] = []
    comments: set[int] = set()
    stack: list[str] = []
    for line in lines:
        if stack:
            _texi_raw_line(line, stack)
            visible.append("")
            continue
        spans = _texi_verb_spans(line)
        comment = next(
            (m for m in TEXI_COMMENT.finditer(line) if not _in_spans(m.start("comment"), spans)),
            None,
        )
        prose = line[: comment.start()] if comment else line
        if comment and not prose.strip() and not comment[0].startswith("@@"):
            comments.add(len(visible))
        command = TEXI_COMMAND.match(prose)
        if command and command[1] in TEXI_RAW:
            stack.append(command[1])
            prose = ""
        visible.append(prose)
    return visible, comments


def _anchor_owner(lines: list[str], index: int, item: int | None) -> int | None:
    """Prefer an item after standalone anchor metadata, else use the open frame item."""
    line = lines[index]
    if line.startswith("@anchor{") and not TEXI_ANCHOR.sub(r"\1", line).strip():
        next_line = _anchor_next_line(lines, index)
        if next_line is not None and TEXI_ITEM.match(lines[next_line]):
            return next_line
    return item


def _is_item_alias(lines: list[str], index: int, owner: int | None) -> bool:
    """Return whether line index is a contiguous @itemx alias of owner."""
    return (
        owner is not None
        and bool(re.match(r"@itemx\b", lines[index]))
        and all(TEXI_ITEM.match(lines[at]) for at in range(owner, index))
    )


def _index_line_anchors(
    lines: list[str],
    index: int,
    item: int | None,
    raw: dict[str, tuple[int, int]],
    owned: dict[int, set[int]],
) -> None:
    """Record all unescaped anchors outside @verb on one table line against their item."""
    line = lines[index]
    spans = _texi_verb_spans(line)
    matches = [
        match
        for match in TEXI_ANCHOR.finditer(line)
        if not _in_spans(match.start() + len(match[1]), spans)
    ]
    if matches and (owner := _anchor_owner(lines, index, item)) is not None:
        owned.setdefault(owner, set()).add(index)
        for match in matches:
            raw.setdefault(match[2].strip(), (index, owner))


def _table_anchors(lines: list[str]) -> dict[str, tuple[int, int, frozenset[int]]]:
    """Index table anchors to following items for metadata lines, else the open item."""
    blocks = _texi_blocks(lines)
    stack: list[str] = []
    items: dict[int, int] = {}
    raw: dict[str, tuple[int, int]] = {}
    owned: dict[int, set[int]] = {}
    for index, line in enumerate(lines):
        containers = [name for name in stack if not name.startswith("if")]
        frame = len(containers)
        if containers and containers[-1] in ("table", "ftable", "vtable"):
            if TEXI_ITEM.match(line) and not _is_item_alias(lines, index, items.get(frame)):
                items[frame] = index
            _index_line_anchors(lines, index, items.get(frame), raw, owned)
        _texi_prose_line(line, blocks, stack)
        depth = sum(not name.startswith("if") for name in stack)
        items = {frame: item for frame, item in items.items() if frame <= depth}
    return {name: (at, item, frozenset(owned[item])) for name, (at, item) in raw.items()}


def _reference_arguments(lines: list[str], index: int, start: int) -> tuple[list[str], int]:
    """Parse reference arguments within three following lines and return the last line."""
    text = lines[index][start:]
    for stop in range(index, min(len(lines), index + REFERENCE_LOOKAHEAD_LINES + 1)):
        args, closed = _texi_ref_arguments(" ".join([text, *lines[index + 1 : stop + 1]]))
        if closed:
            return args, stop + 1
    if len(args) == 1:
        args[0] = re.split(r"[,}]", text, maxsplit=1)[0].strip()
    return args, stop + 1


def _item_libraries(
    lines: list[str],
    sections: list[str],
    source: int,
    target: tuple[int, int | None, frozenset[int]],
    libraries: frozenset[str],
) -> list[str]:
    """Match library names in the owning item body, excluding citing families."""
    anchor, item, same = target
    body = "\n".join(_anchor_item(lines, anchor, item, same))
    citing = {name.split("-")[0].lower() for name in section_names(sections[source], libraries)}
    others = {
        name
        for name in section_names(sections[anchor], libraries)
        if name.split("-")[0].lower() not in citing
    }
    return sorted(
        name
        for name in others
        if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w+])", body, re.IGNORECASE)
    )


def _added_references(lines: list[str], added: set[int]) -> list[tuple[int, int, list[str]]]:
    """Collect unescaped references outside @verb with an added line in each bounded span."""
    numbers = {
        start
        for number in added
        for start in range(max(1, number - REFERENCE_LOOKAHEAD_LINES), min(number, len(lines)) + 1)
    }
    references: list[tuple[int, int, list[str]]] = []
    for number in sorted(numbers):
        line = lines[number - 1]
        spans = _texi_verb_spans(line)
        for ref in TEXI_REF.finditer(line):
            if _in_spans(ref.start("reference"), spans):
                continue
            args, last = _reference_arguments(lines, number - 1, ref.end())
            if not added.isdisjoint(range(number, last + 1)):
                references.append((number, ref.start("reference"), args))
    return references


def _reference_finding(
    path: str,
    visible: tuple[list[str], set[int]],
    sections: list[str],
    added: set[int],
    libraries: frozenset[str],
) -> list[str]:
    """Find deferred local references with comment-aware context and owning item bodies."""
    lines, comments = visible
    anchors = _table_anchors(lines)
    findings: list[str] = []
    for number, column, args in _added_references(lines, added):
        index = number - 1
        before = _reference_context(lines, index, comments)
        if any(args[3:5]):
            continue
        target = anchors.get(args[0])
        if target is None or not sections[index]:
            continue
        if not DEFER_WORDING.search(f"{before} {lines[index][:column]}"):
            continue
        named = _item_libraries(lines, sections, index, target, libraries)
        if named:
            findings.append(
                f"{path}:{number}: the {sections[index]} text defers to @ref{{{args[0]}}}, "
                f"whose item in the {sections[target[0]]} section names {', '.join(named)}"
            )
    return findings


def reference_findings(
    path: str, lines: list[str], added: set[int], libraries: frozenset[str]
) -> list[str]:
    """Find deferred references across comments to libraries in their whole owning items."""
    visible = _reference_lines(lines)
    sections = texi_sections(visible[0])
    return _reference_finding(path, visible, sections, added, libraries)


def _doc_files(tree: Path, base: str, head: str) -> list[tuple[str, list[str], set[int]]]:
    """Return each changed doc/*.texi file with its head lines and added line numbers."""
    files: list[tuple[str, list[str], set[int]]] = []
    for path, hunks, _ in _patch_files(_git(tree, *DIFF_COMMON, "-U0", base, head)):
        added = _added_lines("\n".join(hunks))
        if is_doc_path(path) and added:
            files.append((path, _git(tree, "show", f"{head}:{path}").splitlines(), added))
    return files


def _doc_wrap(tree: Path, base: str, head: str, waiver: str) -> Step:
    """Fail added doc prose lines that end early inside a filled paragraph."""
    files = _doc_files(tree, base, head)
    return _waivable_step(
        "doc-wrap",
        [finding for path, lines, added in files for finding in wrap_findings(path, lines, added)],
        waiver,
        f"no early line break in {len(files)} changed doc file(s)",
        "join each line with the next one, or pass --doc-reason",
    )


def _doc_reference(tree: Path, base: str, head: str, waiver: str) -> Step:
    """Check added doc references against head configure libraries; fail if unavailable."""
    files = _doc_files(tree, base, head)
    libraries: frozenset[str] = frozenset()
    if files:
        try:
            if not _git(tree, "ls-tree", "--name-only", head, "--", "configure").strip():
                return Step("doc-reference", 1, f"configure is absent at checked head {head}")
            libraries = configure_libraries(_git(tree, "show", f"{head}:configure"))
        except (OSError, RuntimeError) as error:
            return Step(
                "doc-reference", 1, f"cannot read configure at checked head {head}: {error}"
            )
        if not libraries:
            return Step(
                "doc-reference", 1, f"configure library lists give no names at checked head {head}"
            )
    return _waivable_step(
        "doc-reference",
        [
            f
            for path, lines, added in files
            for f in reference_findings(path, lines, added, libraries)
        ],
        waiver,
        f"no deferred reference to another section in {len(files)} changed doc file(s)",
        "describe the case in this section, or pass --doc-reason",
    )


def is_test_program_path(name: str) -> bool:
    """Return whether a repository path is a C file directly under a lib*/tests/ directory."""
    parts = PurePosixPath(name).parts
    return (
        len(parts) == 3
        and parts[0].startswith("lib")
        and parts[1] == "tests"
        and parts[2].endswith(".c")
    )


def testprogs_names(makefile: str) -> frozenset[str]:
    """Return the words that TESTPROGS assignments of a Makefile list."""
    names: set[str] = set()
    for line in _fate_lines(makefile):
        kind, groups = _fate_kind(line)
        if kind in ("variable", "registration") and groups[0] == "TESTPROGS":
            names.update(groups[-1].split())
    return frozenset(names)


def registered_test_programs(new_paths: list[str], makefiles: dict[str, str]) -> list[str]:
    """Return new lib*/tests C files whose stem their library Makefile lists in TESTPROGS."""
    programs: list[str] = []
    for path in new_paths:
        if not is_test_program_path(path):
            continue
        makefile = makefiles.get(f"{PurePosixPath(path).parts[0]}/Makefile", "")
        if PurePosixPath(path).stem in testprogs_names(makefile):
            programs.append(path)
    return programs


def _head_makefiles(tree: Path, head: str, paths: list[str]) -> dict[str, str]:
    """Read the head Makefile of each library that owns one of the paths."""
    names = sorted({f"{PurePosixPath(path).parts[0]}/Makefile" for path in paths})
    if not names:
        return {}
    listed = _git(tree, "ls-tree", "-z", "--name-only", head, "--", *names)
    return {name: _git(tree, "show", f"{head}:{name}") for name in filter(None, listed.split("\0"))}


def _test_program(tree: Path, base: str, head: str, waiver: str) -> Step:
    """Ask for a FATE sample and reference test instead of a new lib*/tests program."""
    changed = [
        name
        for name in _changed_paths(tree, base, head, "lib*/tests/*.c")
        if is_test_program_path(name)
    ]
    existing: set[str] = set()
    if changed:
        listed = _git(tree, "ls-tree", "-z", "--name-only", base, "--", *changed)
        existing = set(filter(None, listed.split("\0")))
    new_paths = [name for name in changed if name not in existing]
    programs = registered_test_programs(new_paths, _head_makefiles(tree, head, new_paths))
    if not programs:
        return Step(
            "test-program",
            0,
            f"no new registered program in {len(new_paths)} new lib*/tests file(s)",
        )
    findings = [
        f"{name}: new TESTPROGS program; upstream asks for a FATE test that runs an input "
        "sample and compares the output with a tests/ref reference"
        for name in programs
    ]
    advice = "add a FATE sample test with a tests/ref reference, or pass --test-program-reason"
    return _waivable_step("test-program", findings, waiver, "", advice)


@dataclass(frozen=True, slots=True)
class SemgrepMatch:
    """One validated Semgrep finding with its inclusive physical line span."""

    path: str
    start_line: int
    end_line: int
    check_id: str
    message_line: str


def is_c_source_path(name: str) -> bool:
    """Return whether a path is a library, fftools or checkasm C or header source."""
    return name.endswith((".c", ".h")) and (
        is_source_path(name) or name.startswith("tests/checkasm/")
    )


def _semgrep_span(item: dict[str, object]) -> tuple[int, int] | None:
    """Extract a positive inclusive (start_line, end_line) pair from a Semgrep result."""
    start, end = item.get("start"), item.get("end")
    if not (isinstance(start, dict) and isinstance(end, dict)):
        return None
    first, last = start.get("line"), end.get("line")
    if (
        isinstance(first, int)
        and not isinstance(first, bool)
        and isinstance(last, int)
        and not isinstance(last, bool)
        and 1 <= first <= last
    ):
        return first, last
    return None


def _parse_semgrep_match(item: object) -> SemgrepMatch | None:
    """Validate one Semgrep JSON result entry against the allow-listed schema."""
    if not isinstance(item, dict):
        return None
    path, check_id, extra = item.get("path"), item.get("check_id"), item.get("extra")
    span = _semgrep_span(item)
    # Semgrep prefixes check_id with the dotted rules path; rule ids carry no dot.
    rule_id = check_id.rpartition(".")[2] if isinstance(check_id, str) else ""
    message = extra.get("message") if isinstance(extra, dict) else None
    if (
        span is None
        or not (isinstance(path, str) and path)
        or not rule_id
        or not isinstance(message, str)
    ):
        return None
    return SemgrepMatch(path, span[0], span[1], rule_id, message.partition("\n")[0])


def _partial_parsing_path(error: object) -> str | None:
    """Return the file path of a PartialParsing error, or None for any other error."""
    if not isinstance(error, dict):
        return None
    error_type = error.get("type")
    is_partial = error_type == "PartialParsing" or (
        isinstance(error_type, list) and bool(error_type) and error_type[0] == "PartialParsing"
    )
    path = error.get("path")
    if is_partial and isinstance(path, str) and path:
        return path
    return None


def _syntax_error_path(error: object, requested: frozenset[str] | None) -> str | None:
    """Allow only known Syntax error fields and types for an explicitly requested file."""
    fields = {"type", "path", "code", "level", "message"}
    if not isinstance(error, dict) or not error.keys() <= fields:
        return None
    path = error.get("path")
    code = error.get("code", 3)
    code_type = type(code)
    if (
        error.get("type") != "Syntax error"
        or not isinstance(path, str)
        or not path
        or requested is None
        or path not in requested
        or code_type is not int
        or code != 3
        or error.get("level", "warn") != "warn"
        or not isinstance(error.get("message", ""), str)
    ):
        return None
    return path


def _read_semgrep_lists(
    raw_results: object,
    raw_errors: object,
    scanned_paths: frozenset[str] | None = None,
    *,
    unread_paths: list[str] | None = None,
) -> tuple[list[SemgrepMatch], list[str]] | None:
    """Validate results and partial errors, collecting unread requested files when supplied."""
    if not (isinstance(raw_results, list) and isinstance(raw_errors, list)):
        return None
    matches: list[SemgrepMatch] = []
    for index in range(len(raw_results)):
        match = _parse_semgrep_match(raw_results[index])
        if match is None or (scanned_paths is not None and match.path not in scanned_paths):
            return None
        matches.append(match)
    partial_paths: list[str] = []
    for index in range(len(raw_errors)):
        raw = raw_errors[index]
        path = _partial_parsing_path(raw)
        if path is not None:
            partial_paths.append(path)
        elif unread_paths is not None and (path := _syntax_error_path(raw, scanned_paths)):
            unread_paths.append(path)
        else:
            return None
    return matches, partial_paths


def _read_semgrep_json(
    json_path: Path,
    scanned_paths: frozenset[str] | None = None,
    *,
    unread_paths: list[str] | None = None,
) -> tuple[list[SemgrepMatch], list[str]] | None:
    """Require scan coverage and allow-list JSON, collecting unread files when supplied."""
    try:
        payload = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    paths = payload.get("paths")
    scanned = paths.get("scanned") if isinstance(paths, dict) else None
    if not isinstance(scanned, list) or not all(
        isinstance(scanned[index], str) for index in range(len(scanned))
    ):
        return None
    if scanned_paths is not None and not scanned_paths.issubset(scanned):
        return None
    raw_results, raw_errors = payload.get("results"), payload.get("errors")
    return _read_semgrep_lists(raw_results, raw_errors, scanned_paths, unread_paths=unread_paths)


def _c_rules_error(result: RunResult) -> Step:
    """Format an unrecognised semgrep_scan result as a non-waivable rc 2 step."""
    header = f"command rc: {result.returncode}"
    output = f"{header}\n{result.stdout}" if result.stdout else header
    return Step("c-rules", 2, output)


def _diff_sections(patch: str) -> list[str]:
    """Split a unified diff into one section string per diff --git file header."""
    sections: list[list[str]] = []
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            sections.append([line])
        elif sections:
            sections[-1].append(line)
    return ["\n".join(lines) for lines in sections]


def _c_rules_touched(tree: Path, base: str, head: str) -> dict[str, set[int]]:
    """Pair changed C and header sources with rename-aware added and deletion lines."""
    raw_names = list(
        filter(
            None,
            _git(tree, *C_RULES_DIFF, "--name-only", "-z", base, head, "--", "*.c", "*.h").split(
                "\0"
            ),
        )
    )
    if len(raw_names) > MAX_PATHS:
        raise RuntimeError(f"changed paths exceed MAX_PATHS={MAX_PATHS}: {len(raw_names)}")
    paths = [name for name in raw_names if is_c_source_path(name)]
    if not paths:
        return {}
    sections = _diff_sections(_git(tree, *C_RULES_DIFF, "-U0", base, head, "--", "*.c", "*.h"))
    if len(raw_names) != len(sections):
        raise RuntimeError(
            f"git diff path/patch mismatch: {len(raw_names)} paths, {len(sections)} patches"
        )
    wanted = frozenset(paths)
    return {
        name: _added_lines(section) | _deleted_lines(section)
        for name, section in zip(raw_names, sections, strict=True)
        if name in wanted
    }


def _waiver_text(value: str) -> str:
    """Escape controls and non-ASCII text without changing exact-path matching."""
    return json.dumps(value, ensure_ascii=True)[1:-1]


def _waiver_echo(value: str) -> str:
    """Limit escaped diagnostic values to 160 characters, including a cut mark."""
    escaped = _waiver_text(value)
    if len(escaped) > MAX_WAIVER_ECHO_CHARS:
        return escaped[: MAX_WAIVER_ECHO_CHARS - 3] + "..."
    return escaped


def _waiver_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject repeated JSON fields rather than silently replacing them."""
    entry: dict[str, object] = {}
    for index in range(len(pairs)):
        key, value = pairs[index]
        if key in entry:
            raise ValueError(f"duplicate field: {_waiver_echo(key)}")
        entry[key] = value
    return entry


def _unread_waiver_dates(entry: dict[str, str], today: date) -> tuple[date, date]:
    """Reuse series date and interval validation, classifying expiration separately."""
    category = entry["category"]
    if category not in series.VALID_CATEGORIES:
        raise ValueError("category: expected A, B, C or D")
    try:
        entered = date.fromisoformat(entry["entered"])
    except ValueError as error:
        raise ValueError("entered: invalid YYYY-MM-DD date") from error
    if category == "A" and "expires" not in entry:
        raise ValueError("missing field: expires (category A)")
    try:
        expires = (
            entry.get("expires")
            or (entered + timedelta(days=series.CATEGORY_INTERVALS[category])).isoformat()
        )
    except OverflowError as error:
        raise ValueError("expires: date out of range") from error
    findings = series.Findings()
    series.check_exception_dates({**entry, "expires": expires}, "waiver", findings, date.min)
    if findings.errors:
        raise ValueError("; ".join(findings.errors))
    if entered > today:
        raise ValueError("entered: date is in the future")
    return entered, date.fromisoformat(expires)


def _unread_waiver_object(value: str) -> dict[str, str]:
    """Validate the JSON object against the exact unread-waiver field allow-list."""
    if len(value) > MAX_UNREAD_WAIVER_CHARS:
        raise ValueError(f"JSON: waiver exceeds {MAX_UNREAD_WAIVER_CHARS} characters")
    required = {"path", "rule", "reason", "category", "entered"}
    try:
        raw = json.loads(value, object_pairs_hook=_waiver_object)
    except json.JSONDecodeError as error:
        raise ValueError("JSON: invalid waiver object") from error
    except RecursionError as error:
        raise ValueError("JSON: waiver nesting too deep") from error
    if not isinstance(raw, dict):
        raise ValueError("JSON: expected waiver object")
    unknown = set(raw) - (required | {"expires"})
    missing = required - set(raw)
    if unknown:
        raise ValueError(f"unknown field: {_waiver_echo(sorted(unknown)[0])}")
    if missing:
        raise ValueError(f"missing field: {sorted(missing)[0]}")
    keys = sorted(raw)
    for index in range(len(keys)):
        key = keys[index]
        if not isinstance(raw[key], str) or not raw[key].strip():
            raise ValueError(f"{key}: expected non-empty string")
    if raw["rule"] != "c-rules-unread":
        raise ValueError("rule: expected c-rules-unread")
    return raw


def _parse_unread_waivers(values: list[str], today: date) -> tuple[UnreadWaiver, ...]:
    """Parse validated dated waivers and reject duplicate paths as usage errors."""
    entries: dict[str, UnreadWaiver] = {}
    if len(values) > MAX_PATHS:
        raise ValueError(f"path: at most {MAX_PATHS} waivers allowed")
    for index in range(len(values)):
        raw = _unread_waiver_object(values[index])
        if raw["path"] in entries:
            raise ValueError(f"path: duplicate waiver for {_waiver_echo(raw['path'])}")
        _, expires = _unread_waiver_dates(raw, today)
        entries[raw["path"]] = UnreadWaiver(
            raw["path"], raw["reason"].strip(), raw["category"], expires, expires < today
        )
    return tuple(entries.values())


def _unread_report(unread_paths: list[str], waivers: tuple[UnreadWaiver, ...]) -> Step:
    """Require one live dated waiver per unread path and reject unused waivers."""
    unread = set(unread_paths)
    entries = {waivers[index].path: waivers[index] for index in range(len(waivers))}
    paths = sorted(unread | entries.keys())
    lines: list[str] = []
    failed = False
    for index in range(len(paths)):
        path = paths[index]
        display = _waiver_text(path)
        if path not in unread:
            failed = True
            lines.append(f"unused waiver: {display}")
            continue
        lines.append(
            f"unread: {display}: rules could not read this file; touched lines need a check by hand"
        )
        entry = entries.get(path)
        if entry is None:
            failed = True
            lines.append(f"no waiver: {display}: pass --c-rule-unread-waiver")
        elif entry.expired:
            failed = True
            lines.append(f"expired: {display}: category {entry.category}, expired {entry.expires}")
        else:
            lines.append(
                f"waived: {display}: category {entry.category}, "
                f"expires {entry.expires}: {_waiver_text(entry.reason)}"
            )
    return Step("c-rules", int(failed), "\n".join(lines))


def _c_rules_touches(match: SemgrepMatch, touched_by_path: dict[str, set[int]]) -> bool:
    """Return whether a changed line lies inside the span of the match."""
    if match.path not in touched_by_path:
        raise ValueError(f"unscanned result path: {match.path}")
    span = range(match.start_line, match.end_line + 1)
    return not touched_by_path[match.path].isdisjoint(span)


def _c_rules_origins(tree: Path, base: str, head: str) -> dict[str, tuple[str, str]]:
    """Map each changed head path to its base path and its zero-context diff section."""
    fields = _git(tree, *C_RULES_DIFF, "--name-status", "-z", base, head, "--", "*.c", "*.h")
    names = iter(fields.split("\0"))
    pairs: list[tuple[str, str]] = []
    for status in names:
        if status:
            old = next(names)
            pairs.append((next(names) if status.startswith("R") else old, old))
    sections = _diff_sections(_git(tree, *C_RULES_DIFF, "-U0", base, head, "--", "*.c", "*.h"))
    return {new: (old, text) for (new, old), text in zip(pairs, sections, strict=True)}


def _c_rules_base_line(section: str, line: int) -> int:
    """Translate an unchanged head line to its base line through zero-context hunks."""
    shift = 0
    for match in filter(None, map(HUNK_RANGES.match, section.splitlines())):
        removed, start, added = int(match[1] or "1"), int(match[2]), int(match[3] or "1")
        if line >= start + max(added, 1):
            shift += removed - added
    return line + shift


def _c_rules_introduced(
    tree: Path, base: str, head: str, untouched: list[SemgrepMatch]
) -> set[SemgrepMatch]:
    """Return matches on unchanged lines that a scan of the base files does not show."""
    if not untouched:
        return set()
    origins = _c_rules_origins(tree, base, head)
    attributes = _c_rules_attributes(tree)[0]
    paths: list[str] = []
    with tempfile.TemporaryDirectory(prefix="ffmpeg-c-rules-base-") as directory:
        root = Path(directory) / "sources"
        for name in sorted({match.path for match in untouched}):
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(_git_result(tree, "show", f"{base}:{origins[name][0]}").stdout_bytes)
            if not _c_rules_copy_source(target, target, attributes):
                paths.append(name)
        if not paths:
            return set(untouched)
        result, parsed = _c_rules_scan(root, paths, Path(directory) / "semgrep.json", [])
    if parsed is None:
        raise RuntimeError(f"base scan failed: {_c_rules_error(result).output}")
    known = {(match.path, match.check_id, match.start_line) for match in parsed[0]}
    return {
        match
        for match in untouched
        if (
            match.path,
            match.check_id,
            _c_rules_base_line(origins[match.path][1], match.start_line),
        )
        not in known
    }


def _c_rules_report(  # noqa: PLR0913 - one argument per scan result part.
    matches: list[SemgrepMatch],
    partial_paths: list[str],
    touched_by_path: dict[str, set[int]],
    waivers: Waivers,
    unread_paths: list[str],
    *,
    introduced: set[SemgrepMatch],
) -> Step:
    """Report findings separately from exact-path dated unread-file waivers."""
    unread = _unread_report(unread_paths, waivers.unread)
    findings: list[str] = []
    notes: list[str] = []
    for index in range(len(matches)):
        match = matches[index]
        detail = f"{match.path}:{match.start_line}: {match.check_id}: {match.message_line}"
        if _c_rules_touches(match, touched_by_path):
            findings.append(f"finding: {detail}")
        elif match in introduced:
            findings.append(f"finding (new through another changed line): {detail}")
        else:
            notes.append(f"pre-existing (untouched): {detail}")
    notes.extend(
        f"informational: {partial_paths[index]}: PartialParsing"
        for index in range(len(partial_paths))
    )
    reason = waivers.c_rule.strip()
    lines = ([f"waived: {reason}"] if findings and reason else []) + findings + notes
    if unread.output:
        lines.append(unread.output)
    if findings and not reason:
        lines.append("fix the flagged path, or pass --c-rule-reason")
    elif not findings and not unread_paths:
        lines.append(f"0 finding(s) in {len(touched_by_path)} changed C/header source(s)")
    return Step("c-rules", int(bool(unread.rc or (findings and not reason))), "\n".join(lines))


def _c_rules_read_source(path: Path) -> bytes:
    """Read a regular file, rejecting bare CR line endings and unsupported code-token splices."""
    # Opening a named pipe without a writer would hang before any timeout applies.
    mode = path.stat().st_mode
    if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
        raise OSError(f"{path}: not a regular file")
    source = path.read_bytes()
    if re.search(rb"\r(?!\n)", source):
        raise ValueError("bare CR line endings are not supported")
    _c_lex_lines(source.decode("latin-1"), reject_token_splices=True, positions=False)
    return source


def _c_rules_attributes(tree: Path) -> tuple[set[bytes], list[str]]:
    """Discover contained attributes, rejecting escapes and unsupported source syntax."""
    header = tree / "libavutil/attributes.h"
    if not _c_rules_inside(header, tree):
        return set(), [
            (
                "error: libavutil/attributes.h: resolves outside the checked tree; "
                "attribute blanking skipped"
            )
        ]
    try:
        source = _c_rules_read_source(header)
    except IsADirectoryError:
        return set(), []
    except FileNotFoundError:
        return set(), ["informational: missing libavutil/attributes.h; attribute blanking skipped"]
    except OSError:
        return set(), [
            "informational: libavutil/attributes.h: could not be read; attribute blanking skipped"
        ]
    except ValueError as error:
        return set(), [f"informational: libavutil/attributes.h: {error}"]
    directives = _c_lex_lines(source.decode("latin-1"), positions=False)[1]
    names = re.findall(
        r"(?m)^[ \t]*#[ \t]*define[ \t]+((?:av_|attribute_)[A-Za-z0-9_]+)\b(?!\()",
        "\n".join(directives),
    )
    return {name.encode("ascii") for name in names}, []


def _c_rules_macro_call(line: str, names: set[str]) -> bool:
    """Recognize one balanced invocation of a known macro occupying an entire line."""
    match = re.fullmatch(r"\s*([A-Za-z_]\w*)\s*(\(.*\))\s*", line, re.ASCII)
    if match is None or match[1] not in names:
        return False
    arguments = match[2]
    depth = 0
    for index in range(len(arguments)):
        char = arguments[index]
        depth += (char == "(") - (char == ")")
        if depth <= 0 and index != len(arguments) - 1:
            return False
    return depth == 0


def _c_rules_blank_words(raw: bytes, clean: str, words: re.Pattern[bytes]) -> bytes:
    """Blank attribute spans found only in lexically masked code without moving bytes."""
    blanked = bytearray(raw)
    matches = list(words.finditer(clean.encode("latin-1")))
    for index in range(len(matches)):
        match = matches[index]
        blanked[match.start() : match.end()] = b" " * len(match[0])
    return bytes(blanked)


def _c_rules_directive_words(
    lines: list[bytes],
    code: list[str],
    directives: list[str],
    directive_lines: list[int],
) -> list[bytes] | None:
    """Map each physical line to its directive word, or None when physical and lexed disagree."""
    per_line: list[bytes] = []
    physical_pairs: list[tuple[int, bytes]] = []
    for index in range(len(lines)):
        clean = code[index]
        match = re.match(rb"[ \t]*#[ \t]*([A-Za-z_]\w*)", lines[index])
        word = match.group(1) if not clean.strip() and match is not None else b""
        per_line.append(word)
        if word:
            physical_pairs.append((index, word))
    lexed_pairs: list[tuple[int, bytes]] = []
    if len(directive_lines) != len(directives):
        return None
    for index in range(len(directives)):
        match = re.match(r"(?a)[ \t]*#[ \t]*([A-Za-z_]\w*)", directives[index])
        if match is None:
            continue
        lexed_pairs.append((directive_lines[index], match.group(1).encode("ascii")))
    if physical_pairs != lexed_pairs:
        return None
    return per_line


def _c_rules_arm_joins(directive_words: list[bytes], limit: int) -> list[int]:
    """Map each elif or else line to its closing endif index, skipping nested conditionals."""
    joins = [-1] * len(directive_words)
    stack: list[list[int]] = []
    for index in range(min(len(directive_words), limit)):
        word = directive_words[index]
        if word in {b"if", b"ifdef", b"ifndef"} and len(stack) < limit:
            stack.append([])
        elif word in {b"elif", b"else"} and stack:
            stack[-1].append(index)
        elif word == b"endif" and stack:
            for arm in stack.pop():
                joins[arm] = index
    return joins


def _c_rules_nest(
    clean: str, depth: int, opens: tuple[int, ...]
) -> tuple[int, tuple[int, ...], bool]:
    """Advance brace depth and open parentheses; False when a parenthesis splits a brace pair."""
    paired = True
    for token in re.findall(r"[(){}]", clean):
        if token == "(":
            opens += (depth,)
        elif token == ")":
            paired = paired and opens[-1:] == (depth,)
            opens = opens[:-1]
        else:
            depth += 1 if token == "{" else -1
    return depth, opens, paired


def _c_rules_depths(
    lines: list[bytes], code: list[str], directive_words: list[bytes] | None
) -> list[int]:
    """Track per-line brace depth, or -1 after conditional arms or macro arguments disagree."""
    if directive_words is None:
        return [-1] * len(lines)
    depths: list[int] = []
    stack: list[tuple[tuple[int, tuple[int, ...]], set[tuple[int, tuple[int, ...]]], bool]] = []
    depth: tuple[int, tuple[int, ...]] = (0, ())
    valid = True
    for index in range(len(lines)):
        clean = code[index]
        word = directive_words[index]
        if word in {b"if", b"ifdef", b"ifndef"} and len(stack) < len(lines):
            stack.append((depth, set(), False))
        elif word in {b"elif", b"else"} and stack:
            entry, ends, has_else = stack[-1]
            ends.add(depth)
            stack[-1] = (entry, ends, has_else or word == b"else")
            depth = entry
        elif word == b"endif" and stack:
            entry, ends, has_else = stack.pop()
            valid = valid and ends <= {depth} and (has_else or entry == depth)
        elif word in {b"if", b"ifdef", b"ifndef", b"elif", b"else", b"endif"}:
            return [-1] * len(lines)
        level = depth[0]
        *nested, paired = _c_rules_nest(clean, *depth)
        depth = (nested[0], nested[1])
        valid = valid and paired
        depths.append(level if valid else -1)
    if stack:
        return [-1] * len(lines)
    return depths


def _c_rules_attr_token(token: str, attr_depth: int) -> tuple[int, bool]:
    """Advance attribute-group parenthesis depth and plain-rparen flag for one token."""
    if token in {";", "{", "}"}:
        return 0, False
    if attr_depth >= 2:
        if token == "(":
            next_depth = attr_depth + 1
        elif token == ")":
            next_depth = attr_depth - 1 if attr_depth > 2 else 0
        else:
            next_depth = attr_depth
        return next_depth, False
    if attr_depth == 1 and token == "(":
        return 2, False
    if token in {"__attribute__", "__attribute", "__declspec"}:
        return 1, False
    return 0, token == ")"


def _c_rules_init_token(
    token: str, depth: int, attr_depth: int, in_init: bool, paren_depth: int
) -> tuple[bool, int]:
    """Advance file-scope initializer flag and plain-parenthesis depth for one token."""
    if depth != 0:
        return in_init, 0
    if token == ";":
        return False, 0
    if token in {"{", "}"}:
        return in_init, 0
    if token == "(":
        return in_init, paren_depth + 1
    if token == ")":
        return in_init, max(0, paren_depth - 1)
    return in_init or (token == "=" and attr_depth == 0 and paren_depth == 0), paren_depth


def _c_rules_scan_line(
    clean: str, state: tuple[int, bool, bool, bool, int, bool, int]
) -> tuple[int, bool, bool, bool, int, bool, int]:
    """Advance brace depth, boundary state, header and initializer context across a line."""
    depth, _, in_function, after_rparen, attr_depth, in_init, paren_depth = state
    tokens = re.findall(r"(?a)\w+|[^ \t\r\f\v]", clean)
    if not tokens:
        return state
    closed_function = False
    for index in range(len(tokens)):
        token = tokens[index]
        closed_function = False
        if token == "{":
            if depth == 0:
                in_function = after_rparen and not in_init
            depth += 1
        elif token == "}":
            depth -= 1
            closed_function = depth == 0 and in_function
            in_function = in_function and depth > 0
        attr_depth, after_rparen = _c_rules_attr_token(token, attr_depth)
        in_init, paren_depth = _c_rules_init_token(token, depth, attr_depth, in_init, paren_depth)
    at_boundary = tokens[-1] == ";" or closed_function
    return depth, at_boundary, in_function, after_rparen, attr_depth, in_init, paren_depth


def _c_rules_arm_state(
    word: bytes,
    clean: str,
    state: tuple[int, bool, bool, bool, int, bool, int],
    stack: list[
        tuple[
            tuple[int, bool, bool, bool, int, bool, int],
            tuple[bool, bool, bool, int, bool, int],
            bool,
        ]
    ],
    limit: int,
) -> tuple[tuple[int, bool, bool, bool, int, bool, int], bool]:
    """Update per-arm boundary, header and initializer state across conditional directives."""
    if word not in {b"if", b"ifdef", b"ifndef", b"elif", b"else", b"endif"}:
        return state, True
    if word in {b"if", b"ifdef", b"ifndef"} and len(stack) < limit:
        stack.append((state, (True, True, True, 0, False, 0), False))
        return state, True
    if word in {b"elif", b"else"} and stack and not stack[-1][2]:
        entry, flags_ok, _ = stack[-1]
        combined = (
            flags_ok[0] and state[1],
            flags_ok[1] and state[2],
            flags_ok[2] and state[3],
            max(flags_ok[3], state[4]),
            flags_ok[4] or state[5],
            max(flags_ok[5], state[6]),
        )
        stack[-1] = (entry, combined, word == b"else")
        return entry, True
    if word == b"endif" and stack:
        entry, flags_ok, has_else = stack.pop()
        return (
            state[0],
            flags_ok[0] and state[1] and (has_else or entry[1]),
            flags_ok[1] and state[2] and (has_else or entry[2]),
            flags_ok[2] and state[3] and (has_else or entry[3]),
            max(flags_ok[3], state[4], 0 if has_else else entry[4]),
            flags_ok[4] or state[5] or (not has_else and entry[5]),
            max(flags_ok[5], state[6], 0 if has_else else entry[6]),
        ), True
    return (state[0], False, False, False, 0, False, 0), False


def _c_rules_arm_join_next(arm_joins: list[int] | None, index: int) -> int:
    """Return the first line after a precomputed endif for an elif or else arm, or -1."""
    if arm_joins is None:
        return -1
    join = arm_joins[index]
    return join + 1 if join >= 0 else -1


def _c_rules_blank_call_tail_should_blank(stripped: str) -> bool:
    """Blank the call when the first remaining code line starts a new declaration."""
    if not stripped:
        return False
    first = stripped[0]
    return first == "_" or ("a" <= first <= "z") or ("A" <= first <= "Z")


def _c_rules_attribute_projection(code: list[str], words: re.Pattern[bytes] | None) -> list[str]:
    """Return masked code lines with each attribute token replaced by spaces."""
    if words is None:
        return code
    projected: list[str] = []
    for line in code:
        raw = line.encode("latin-1")
        projected.append(_c_rules_blank_words(raw, line, words).decode("latin-1"))
    return projected


def _c_rules_blank_call_tail_skip(
    word: bytes, nest: int, index: int, arm_joins: list[int] | None
) -> tuple[int, int, bool]:
    """Advance one physical line while skipping a preprocessor arm."""
    if word in {b"if", b"ifdef", b"ifndef"}:
        return index + 1, nest + 1, True
    if word in {b"elif", b"else"} and nest == 0:
        next_line = _c_rules_arm_join_next(arm_joins, index)
        if next_line >= 0:
            return next_line, 0, False
    if word == b"endif":
        if nest == 0:
            return index + 1, 0, False
        return index + 1, nest - 1, True
    return index + 1, nest, True


def _c_rules_blank_call_tail(
    code: list[str],
    directive_words: list[bytes],
    start: int,
    arm_joins: list[int] | None,
) -> bool:
    """Walk the single preprocessor path after a macro call and decide whether to blank it."""
    skip = False
    nest = 0
    index = start
    limit = len(code)
    while index < limit:
        word = directive_words[index]
        stripped = code[index].lstrip(" \t\r\f\v")
        if not skip:
            if word in {b"if", b"ifdef", b"ifndef"}:
                return False
            if word in {b"elif", b"else"}:
                next_line = _c_rules_arm_join_next(arm_joins, index)
                if next_line >= 0:
                    index = next_line
                    continue
                skip = True
                index += 1
                continue
            if word == b"endif":
                index += 1
                continue
            if word or not stripped:
                index += 1
                continue
            return _c_rules_blank_call_tail_should_blank(stripped)
        index, nest, skip = _c_rules_blank_call_tail_skip(word, nest, index, arm_joins)
    return True


def _c_rules_blank_call(
    raw: bytes,
    clean: str,
    names: set[str],
    continuation: tuple[list[str], list[bytes], int, list[int]],
) -> bool:
    """Decide whether one boundary line is a standalone macro call not opening a body."""
    invocation = re.fullmatch(rb"[ \t]*([A-Za-z_]\w*)[ \t]*\(.*\)[ \t\r]*", raw)
    if (
        invocation is None
        or invocation.start(1) != len(clean) - len(clean.lstrip(" \t\r\f\v"))
        or not _c_rules_macro_call(clean, names)
        or raw[clean.rfind(")") + 1 :].strip(b" \t\r")
    ):
        return False
    code, directive_words, next_line, arm_joins = continuation
    return _c_rules_blank_call_tail(code, directive_words, next_line, arm_joins)


def _c_rules_body_ends(body: str, complete: set[str]) -> bool:
    """Return whether a macro body leaves no declaration open for the next line."""
    text = body.rstrip()
    opens: list[int] = []
    start = 0
    for index, char in enumerate(text):
        if char in "({":
            opens.append(index)
        elif char in ")}":
            if not opens or text[opens[-1]] + char not in ("()", "{}"):
                return False
            start = opens.pop()
    if opens or not text or text[-1] not in ")}":
        return not opens and text[-1:] in ("", ";")
    opener = text[:start].rstrip()
    if text[-1] == "}":
        return opener.endswith(")")
    return not opener or re.split(r"\W", opener, flags=re.ASCII)[-1] in complete


def _c_rules_complete_macros(directives: list[str]) -> set[str]:
    """Name the function-like macros whose every definition is a complete declaration."""
    bodies: dict[str, list[str]] = {}
    for directive in directives:
        match = re.match(r"(?as)[ \t]*#[ \t]*define[ \t]+([A-Za-z_]\w*)\([^()]*\)(.*)", directive)
        if match is not None:
            bodies.setdefault(match[1], []).append(match[2])
    complete: set[str] = set()
    for _ in range(MAX_MACRO_CHAIN):
        found = {
            name
            for name, texts in bodies.items()
            if all(_c_rules_body_ends(text, complete) for text in texts)
        }
        if found == complete:
            break
        complete = found
    return complete


def _c_rules_blank(source: bytes, attributes: set[bytes]) -> bytes:
    """Blank code attributes and file-scope macro calls, preserving all noncode bytes."""
    text = source.decode("latin-1")
    code, directives, directive_lines = _c_lex_lines(text, positions=True)
    names = _c_rules_complete_macros(directives)
    words = re.compile(rb"\b(?:" + b"|".join(sorted(attributes)) + rb")\b") if attributes else None
    lines = source.split(b"\n")
    mapped = _c_rules_directive_words(lines, code, directives, directive_lines)
    arm_joins = _c_rules_arm_joins(mapped if mapped is not None else [b""] * len(lines), len(lines))
    directive_words = mapped if mapped is not None else [b""] * len(lines)
    projection = _c_rules_attribute_projection(code, words)
    depths = _c_rules_depths(lines, code, mapped)
    state = (0, True, False, False, 0, False, 0)
    stack: list[
        tuple[
            tuple[int, bool, bool, bool, int, bool, int],
            tuple[bool, bool, bool, int, bool, int],
            bool,
        ]
    ] = []
    valid = mapped is not None
    for index in range(len(lines)):
        raw, clean = lines[index], code[index]
        state, ok = _c_rules_arm_state(directive_words[index], clean, state, stack, len(lines))
        valid = valid and ok
        if (
            mapped is not None
            and valid
            and depths[index] == 0
            and state[1]
            and _c_rules_blank_call(
                raw, clean, names, (projection, directive_words, index + 1, arm_joins)
            )
        ):
            lines[index] = re.sub(rb"[^\r]", b" ", raw)
            state = (
                state[0] + clean.count("{") - clean.count("}"),
                True,
                False,
                False,
                0,
                False,
                0,
            )
        else:
            if words is not None:
                lines[index] = _c_rules_blank_words(raw, clean, words)
            state = _c_rules_scan_line(clean, state)
    return b"\n".join(lines)


def _c_rules_inside(path: Path, root: Path) -> bool:
    """Require the resolved path to remain inside its resolved root."""
    return path.resolve().is_relative_to(root.resolve())


def _c_rules_copy_source(source: Path, target: Path, attributes: set[bytes]) -> str:
    """Copy blanked supported bytes, or return an unread or unsupported-syntax reason."""
    try:
        content = _c_rules_read_source(source)
    except OSError:
        return "could not be read"
    except ValueError as error:
        return str(error)
    else:
        target.write_bytes(_c_rules_blank(content, attributes))
    return ""


def _c_rules_scan_root(
    tree: Path, paths: list[str], directory: str
) -> tuple[Path, list[str], list[str], list[str]]:
    """Copy contained supported files, skipping directories, unsupported syntax and escapes."""
    attributes, notices = _c_rules_attributes(tree)
    root = Path(directory) / "sources"
    root.mkdir()
    escaped: list[str] = []
    unread: list[str] = []
    if not _c_rules_inside(tree / "libavutil/attributes.h", tree):
        escaped.append("libavutil/attributes.h")
    for index in range(len(paths)):
        name = paths[index]
        if name in escaped:
            continue
        source, target = tree / name, root / name
        reason = ""
        if not _c_rules_inside(source, tree):
            reason = "resolves outside the checked tree"
        elif not _c_rules_inside(target, root):
            reason = "resolves outside the scratch root"
        if reason:
            escaped.append(name)
            notices.append(f"error: {_waiver_text(name)}: {reason}")
            continue
        if source.is_dir():
            unread.append(name)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        reason = _c_rules_copy_source(source, target, attributes)
        if reason:
            unread.append(name)
            notice = f"informational: {_waiver_text(name)}: {reason}"
            if notice not in notices:
                notices.append(notice)
    return root, notices, escaped, unread


def _c_rules_scan(
    scan_root: Path, paths: list[str], json_path: Path, unread_paths: list[str]
) -> tuple[RunResult, tuple[list[SemgrepMatch], list[str]] | None]:
    """Run the unchanged scanner argv and validate coverage for the accepted scratch paths."""
    argv = [
        "bash",
        str(SEMGREP_SCAN),
        f"--rules={SEMGREP_FFMPEG_RULES}",
        f"--json-output={json_path}",
        "--max-target-bytes=0",
        *paths,
    ]
    result = _run(argv, scan_root, timeout=C_RULES_TIMEOUT)
    lines = result.stdout.splitlines()
    has_warning = any(lines[index].startswith("semgrep_scan:") for index in range(len(lines)))
    parsed = (
        _read_semgrep_json(json_path, frozenset(paths), unread_paths=unread_paths)
        if result.returncode in (0, 1) and not has_warning and not result.timed_out
        else None
    )
    return result, parsed


def _c_rules(
    tree: Path, base: str, head: str, waiver: str, unread_waivers: tuple[UnreadWaiver, ...] = ()
) -> Step:
    """Scan contained supported sources, report unread files and reject all escapes."""
    touched_by_path = _c_rules_touched(tree, base, head)
    if not touched_by_path:
        unused = _unread_report([], unread_waivers)
        return Step(
            "c-rules",
            unused.rc,
            unused.output or "no added or modified C or header source in the range",
        )
    paths = list(touched_by_path)
    unread_paths: list[str] = []
    with tempfile.TemporaryDirectory(prefix="ffmpeg-c-rules-") as directory:
        scan_root, notices, escaped, unread = _c_rules_scan_root(tree, paths, directory)
        unread_paths.extend(unread)
        paths = [path for path in paths if path not in escaped and path not in unread_paths]
        unread_waivers = tuple(entry for entry in unread_waivers if entry.path not in escaped)
        if not paths:
            unused = _unread_report(unread_paths, unread_waivers)
            return Step(
                "c-rules",
                2 if escaped else unused.rc,
                "\n".join([*notices, unused.output]).rstrip("\n"),
            )
        prepared_unread = list(unread_paths)
        result, parsed = _c_rules_scan(
            scan_root, paths, Path(directory) / "semgrep.json", unread_paths
        )
    if parsed is None:
        step = _c_rules_error(result)
        scan_paths = set(paths)
        filtered_waivers = tuple(entry for entry in unread_waivers if entry.path not in scan_paths)
        unused = _unread_report(prepared_unread, filtered_waivers)
        if unused.output:
            output = step.output.rstrip("\n")
            step = Step(step.name, 2, f"{output}\n{unused.output}")
    else:
        step = _c_rules_report(
            parsed[0],
            parsed[1],
            touched_by_path,
            Waivers(c_rule=waiver, unread=unread_waivers),
            unread_paths,
            introduced=_c_rules_introduced(
                tree,
                base,
                head,
                [match for match in parsed[0] if not _c_rules_touches(match, touched_by_path)],
            ),
        )
    return Step(step.name, 2 if escaped else step.rc, "\n".join([*notices, step.output]))


DOCSTRING_COVERAGE = re.compile(
    r"^Docstring coverage: \d+\.\d{2}% "
    r"\(\d+/\d+ covered, counted: \d+, covered: \d+, threshold: \d+(?:\.\d+)?%\)$"
)


def docstring_result(returncode: int, output: str, waiver: str = "") -> Step:
    """Classify Praetor docstrings output through the coverage-line allow-list."""
    first_line = output.partition("\n")[0].removesuffix("\r")
    body = output.rstrip("\r\n")
    if returncode in (0, 1) and DOCSTRING_COVERAGE.fullmatch(first_line):
        if returncode == 0:
            return Step("docstrings", 0, body)
        reason = waiver.strip()
        if reason:
            return Step("docstrings", 0, f"waived: {reason}\n{body}")
        advice = "add a doc comment to each listed function, or pass --docstring-reason"
        return Step("docstrings", 1, f"{body}\n{advice}")
    header = f"engine exit status: {returncode}"
    return Step("docstrings", 2, f"{header}\n{body}" if body else header)


def _docstrings(tree: Path, base: str, head: str, waiver: str) -> Step:
    """Run the pinned Praetor engine's diff-scoped docstring check on base..head."""
    argv = [
        "bash",
        str(REPO_ROOT / ENGINE_SCRIPT),
        "docstrings",
        "check",
        f"--path={tree}",
        f"--base={base}",
        f"--head={head}",
    ]
    result = _run(argv, REPO_ROOT, timeout=DOCSTRINGS_TIMEOUT)
    return docstring_result(result.returncode, result.stdout, waiver)


def _collect(name: str, action: Callable[[], Step]) -> Step:
    """Run one check and capture unexpected tool or I/O errors as rc 2."""
    try:
        return action()
    except (OSError, RuntimeError, ValueError) as error:
        return Step(name, 2, str(error))


def _checks(tree: Path, base: str, head: str, waivers: Waivers) -> list[Step]:
    """Collect every independent check even when another check fails."""
    with tempfile.TemporaryDirectory(prefix="ffmpeg-upstream-lint-") as directory:
        scratch = Path(directory)
        return [
            _collect("pre-commit", lambda: _precommit(tree, base, head, scratch)),
            _collect("commit-msg", lambda: _commit_messages(tree, base, head, scratch)),
            _collect("patcheck", lambda: _patcheck(tree, base, head, scratch)),
            _collect("developer.texi", lambda: _mechanical(tree, base, head)),
            _collect("fate-deps", lambda: _fate_deps(tree, base, head)),
            _collect("fate-refs", lambda: _fate_refs(tree, base, head)),
            _collect("fate-drop", lambda: _fate_drop(tree, base, head)),
            _collect(
                "regression-test", lambda: _regression_test(tree, base, head, waivers.no_test)
            ),
            _collect(
                "revert-proof",
                lambda: _revert_proof(
                    tree, base, head, waivers.revert_proofs, waivers.no_revert_proof
                ),
            ),
            _collect("diagnostic-citation", lambda: _diagnostic_citation(tree, base, head)),
            _collect("claim-scope", lambda: _claim_scope(tree, base, head, waivers.claim)),
            _collect("doc-terms", lambda: _doc_terms(tree, base, head, waivers.doc)),
            _collect("doc-wrap", lambda: _doc_wrap(tree, base, head, waivers.doc)),
            _collect("doc-reference", lambda: _doc_reference(tree, base, head, waivers.doc)),
            _collect("test-program", lambda: _test_program(tree, base, head, waivers.test_program)),
            _collect("c-rules", lambda: _c_rules(tree, base, head, waivers.c_rule, waivers.unread)),
            _collect("docstrings", lambda: _docstrings(tree, base, head, waivers.docstring)),
        ]


def _add_revert_proof_options(parser: argparse.ArgumentParser) -> None:
    """Register the revert-proof record option and its waiver option."""
    parser.add_argument(
        "--revert-proof",
        type=Path,
        action="append",
        default=[],
        help=(
            "measured revert_proof.py JSON record for one fix commit; repeatable "
            "(one valid record per commit satisfies the step; stale or passing-without-fix "
            "records are ignored when a valid one exists, malformed ones remain findings)"
        ),
    )
    parser.add_argument(
        "--no-revert-proof-reason",
        default="",
        help=(
            "why the fix commits in the range carry no revert-proof record; "
            "waives the revert-proof step"
        ),
    )


def _parser() -> argparse.ArgumentParser:
    """Build the command line parser with the range options and one waiver per step."""
    parser = DisplayArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tree", type=Path, required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--report", type=Path)
    parser.add_argument(
        "--no-test-reason",
        default="",
        help=(
            "why the fix commits in the range carry no test, or why the changed tests "
            "do not name them; waives the regression-test step"
        ),
    )
    _add_revert_proof_options(parser)
    parser.add_argument(
        "--claim-reason",
        default="",
        help="why a multi-site claim is backed by one source hunk; "
        "waives that claim-scope rule only",
    )
    parser.add_argument(
        "--doc-reason",
        default="",
        help="why the added docs may leave out a case the doc-terms step names, break a line "
        "early or defer to another section; waives the doc-terms, doc-wrap and doc-reference steps",
    )
    parser.add_argument(
        "--test-program-reason",
        default="",
        help="why a new lib*/tests program cannot be a FATE sample test; waives that step",
    )
    parser.add_argument(
        "--c-rule-reason",
        default="",
        help=(
            "why a finding in .semgrep-ffmpeg.yml does not apply to the touched path; "
            "waives findings only, never unread files or tool errors"
        ),
    )
    parser.add_argument(
        "--c-rule-unread-waiver",
        action="append",
        default=[],
        metavar="JSON",
        help='repeat per unread file: {"path":"libavutil/x.c","rule":"c-rules-unread",'
        '"reason":"manual review","category":"C","entered":"2026-11-19"}; '
        "exact fields path, rule, reason, category, entered, optional expires (YYYY-MM-DD); "
        "A requires expires at entered + 1..90 days; B/C/D use 3/10/120 days; "
        "expiry day is live; unused waivers fail",
    )
    parser.add_argument(
        "--docstring-reason",
        default="",
        help="why changed functions fall below the docstring threshold; waives that step",
    )
    return parser


def _write_report(report: str, target: Path | None) -> bool:
    """Render a report safely at the terminal and optional UTF-8 file boundary."""
    try:
        report = display_text(report)
        emit_text(report, sys.stdout)
        if target:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(report, encoding="utf-8")
    except (OSError, UnicodeError) as error:
        emit_text(f"report: {error}\n", sys.stderr)
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    """Run all upstream checks, print their statuses, and optionally save a report."""
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        unread = _parse_unread_waivers(args.c_rule_unread_waiver, _TODAY())
    except ValueError as error:
        return parser.error(f"--c-rule-unread-waiver: {error}")
    tree, base, head = args.tree.resolve(), args.base, args.head
    token = _DEADLINE.set(time.monotonic() + RUN_TIMEOUT)
    try:
        base, head = _prepare(tree, base, head)
        waivers = Waivers(
            no_test=args.no_test_reason,
            no_revert_proof=args.no_revert_proof_reason,
            claim=args.claim_reason,
            doc=args.doc_reason,
            test_program=args.test_program_reason,
            c_rule=args.c_rule_reason,
            docstring=args.docstring_reason,
            unread=unread,
            revert_proofs=tuple(args.revert_proof),
        )
        steps = _checks(tree, base, head, waivers)
        _remaining(0)
    except (OSError, RuntimeError, ValueError) as error:
        steps = [Step("preflight", 2, str(error))]
    finally:
        _DEADLINE.reset(token)
    report = (
        f"tree: {tree}\nbase: {base}\nhead: {head}\n\n"
        + "\n\n".join(f"step: {step.name} rc: {step.rc}\n{step.output.rstrip()}" for step in steps)
        + "\n"
    )
    if not _write_report(report, args.report):
        return 2
    return 2 if steps[0].name == "preflight" else int(any(step.rc for step in steps))


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        finish_process_output()
