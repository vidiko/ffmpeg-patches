# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Tests for repository semgrep rules."""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess  # nosec B404 - subprocess run for semgrep CLI tool.
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from scripts import upstream_lint
from tests.helpers import isolated_git_environment

ROOT = Path(__file__).resolve().parent.parent
# Semgrep prints a rule configuration warning on stderr and still exits 0.
RULE_WARNING_RE = re.compile(r"^Rule \S+ contains .*$", re.MULTILINE)

# CPython Lib/argparse.py: 3.13.15 lines 1427, 2391 and 3.14.8 lines 1465, 2473.
# argparse reads -U0, -U3, -O2, -v, and -I. as options
# on Python 3.9 through 3.15 (measured 2026-12-03).
# Value, rule match, argparse rejection before 3.14, argparse rejection from 3.14.
ARGPARSE_VALUE_CASES = (
    ("-DFOO=1", True, True, True),
    ("-DFOO", True, True, True),
    ("-Wall", True, True, True),
    ("-I/usr/include", True, True, True),
    ("-I.", True, True, True),
    ("-x=1", True, True, True),
    ("-D\t", True, True, True),
    ("-1x", True, True, False),
    ("-1=file", True, True, False),
    ("-12suffix", True, True, False),
    ("-.5x", True, True, False),
    ("-1.5x", True, True, False),
    ("-5", False, False, False),
    ("-12", False, False, False),
    ("-0.5", False, False, False),
    ("-1.5", False, False, False),
    ("-.5", False, False, False),
    ("-", False, False, False),
    ("-DFOO=1 -DBAR=2", False, False, False),
    ("-x y", False, False, False),
    ("-DFOO=1 ", False, False, False),
    ("-1=a b", False, False, False),
    # These shapes can also appear as a following switch.
    ("-z", False, True, True),
    ("-rf", False, True, True),
    ("-v", False, True, True),
    ("-D", False, True, True),
    ("-U0", False, True, True),
    ("-U3", False, True, True),
    ("-O2", False, True, True),
)

FIXTURE_SOURCE = """# SPDX-License-Identifier: EUPL-1.2
\"\"\"Fixture functions for semgrep rule testing.\"\"\"

import logging
import sys

log = logging.getLogger(__name__)


def case_flagged_oserror():
    \"\"\"Flagged: OSError returning empty list.\"\"\"
    try:
        pass
    except OSError:
        return []


def case_flagged_permission_error():
    \"\"\"Flagged: PermissionError returning empty string.\"\"\"
    try:
        pass
    except PermissionError as exc:
        return ""


def case_flagged_tuple_value_os():
    \"\"\"Flagged: Tuple with OSError returning empty dict.\"\"\"
    try:
        pass
    except (ValueError, OSError):
        return {}


def case_flagged_tuple_fnf_permission():
    \"\"\"Flagged: Tuple with PermissionError returning 0.\"\"\"
    try:
        pass
    except (FileNotFoundError, PermissionError):
        return 0


def case_flagged_fnf():
    \"\"\"Flagged: FileNotFoundError returning empty string.\"\"\"
    try:
        pass
    except FileNotFoundError:
        return ""


def case_flagged_fnf_as_exc():
    \"\"\"Flagged: FileNotFoundError as exc returning empty list.\"\"\"
    try:
        pass
    except FileNotFoundError as exc:
        return []


def case_flagged_state_then_empty():
    \"\"\"Flagged: OSError mutating state before returning empty list.\"\"\"
    try:
        pass
    except OSError:
        state = 1
        return []


def case_not_flagged_print_stderr_then_empty():
    \"\"\"Not flagged: OSError printed to stderr returning empty list.\"\"\"
    try:
        pass
    except OSError as exc:
        print(exc, file=sys.stderr)
        return []


def case_not_flagged_stderr_write_then_empty():
    \"\"\"Not flagged: OSError written to stderr returning empty string.\"\"\"
    try:
        pass
    except OSError as exc:
        sys.stderr.write(str(exc))
        return ""


def case_not_flagged_logged_then_empty():
    \"\"\"Not flagged: OSError logged returning empty dict.\"\"\"
    try:
        pass
    except OSError as exc:
        log.warning("warning: %s", exc)
        return {}


def case_not_flagged_oserror_raise():
    \"\"\"Not flagged: OSError re-raised.\"\"\"
    try:
        pass
    except OSError:
        raise


def case_not_flagged_oserror_print_err():
    \"\"\"Not flagged: OSError printed to stderr returning 1.\"\"\"
    try:
        pass
    except OSError as exc:
        sys.stderr.write(str(exc))
        return 1
"""

POPEN_PIPE_WAIT_FIXTURE = """# SPDX-License-Identifier: EUPL-1.2
\"\"\"Fixture functions for popen-pipe-wait semgrep rule testing.\"\"\"

import os
import signal
import subprocess
from subprocess import PIPE, Popen


def read_helper_output(proc, deadline):
    \"\"\"Simulate helper reading process pipe until deadline.\"\"\"
    pass


def log_process(target):
    \"\"\"Simulate a helper that records the process and reads no pipe.\"\"\"
    pass


def case_flagged_stdout_pipe():
    \"\"\"Flagged: stdout=PIPE then wait().\"\"\"
    proc = subprocess.Popen(["ls"], stdout=subprocess.PIPE)
    proc.wait(timeout=10)


def case_flagged_stderr_pipe():
    \"\"\"Flagged: stderr=PIPE then wait().\"\"\"
    proc = subprocess.Popen(["ls"], stderr=subprocess.PIPE)
    proc.wait(timeout=10)


def case_flagged_with_popen():
    \"\"\"Flagged: with Popen(... stdout=PIPE ...) as p then p.wait().\"\"\"
    with Popen(["ls"], stdout=PIPE) as proc:
        proc.wait(timeout=10)


def case_flagged_signal_then_wait():
    \"\"\"Flagged: signal sent before wait without pipe consumption.\"\"\"
    proc = subprocess.Popen(["ls"], stdout=subprocess.PIPE)
    proc.send_signal(signal.SIGINT)
    proc.wait(timeout=10)


def case_flagged_pid_passed():
    \"\"\"Flagged: pid passed to killpg before wait without pipe consumption.\"\"\"
    proc = subprocess.Popen(["ls"], stderr=subprocess.PIPE)
    os.killpg(proc.pid, signal.SIGTERM)
    proc.wait(timeout=10)


def case_flagged_wait_in_try_then_finally_kill(self):
    \"\"\"Flagged: wait in try block then kill and wait in finally.\"\"\"
    proc = None
    try:
        proc = subprocess.Popen(["ls"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        proc.wait(timeout=10)
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def case_flagged_process_asserted_after_wait(self):
    \"\"\"Flagged: process asserted after wait without pipe consumption.\"\"\"
    proc = subprocess.Popen(["ls"], stdout=subprocess.PIPE)
    proc.wait(timeout=10)
    self.assertIsNotNone(proc)


def case_flagged_unrelated_helper():
    \"\"\"Flagged: process passed to a helper that does not read its pipes.\"\"\"
    proc = subprocess.Popen(["ls"], stdout=subprocess.PIPE)
    log_process(proc)
    proc.wait(timeout=10)


def case_flagged_unrelated_helper_on_pipe():
    \"\"\"Flagged: pipe passed to a helper that does not read it.\"\"\"
    proc = subprocess.Popen(["ls"], stderr=subprocess.PIPE)
    log_process(proc.stderr)
    proc.wait(timeout=10)


def case_flagged_both_pipes_stdout_read():
    \"\"\"Flagged: both pipes, only stdout read before wait().\"\"\"
    proc = subprocess.Popen(["ls"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    proc.stdout.read()
    proc.wait(timeout=10)


def case_flagged_both_pipes_stderr_iterated():
    \"\"\"Flagged: both pipes, only stderr iterated before wait().\"\"\"
    proc = subprocess.Popen(["ls"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    for line in proc.stderr:
        pass
    proc.wait(timeout=10)


def case_flagged_both_pipes_helper_on_stdout():
    \"\"\"Flagged: both pipes, a read helper drains only stdout.\"\"\"
    proc = subprocess.Popen(["ls"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    read_helper_output(proc.stdout, 10.0)
    proc.wait(timeout=10)


def case_flagged_with_both_pipes_stderr_read():
    \"\"\"Flagged: with block, both pipes, only stderr read.\"\"\"
    with Popen(["ls"], stdout=PIPE, stderr=PIPE) as proc:
        proc.stderr.read()
        proc.wait(timeout=10)


def case_flagged_other_proc_communicate():
    \"\"\"Flagged: another process communicates, the piped one is only waited.\"\"\"
    proc = subprocess.Popen(["ls"], stdout=subprocess.PIPE)
    other = subprocess.Popen(["ls"])
    other.communicate(timeout=10)
    proc.wait(timeout=10)


def case_flagged_communicate_after_wait():
    \"\"\"Flagged: wait() runs before communicate() drains the pipe.\"\"\"
    proc = subprocess.Popen(["ls"], stderr=subprocess.PIPE)
    proc.wait(timeout=10)
    proc.communicate(timeout=10)


def case_ok_pipe_read_by_helper():
    \"\"\"OK: pipe read by helper before wait in finally.\"\"\"
    proc = subprocess.Popen(["ls"], stdout=subprocess.PIPE)
    try:
        read_helper_output(proc, 10.0)
    finally:
        proc.wait(timeout=5)
        proc.stdout.close()


def case_ok_pipe_read_directly():
    \"\"\"OK: pipe read directly before wait.\"\"\"
    proc = subprocess.Popen(["ls"], stdout=subprocess.PIPE)
    proc.stdout.read()
    proc.wait(timeout=10)


def case_ok_pipe_iterated():
    \"\"\"OK: pipe lines iterated before wait.\"\"\"
    proc = subprocess.Popen(["ls"], stdout=subprocess.PIPE)
    for line in proc.stdout:
        pass
    proc.wait(timeout=10)


def case_ok_wait_after_with_block():
    \"\"\"OK: wait called after with block ends.\"\"\"
    with Popen(["ls"], stdout=PIPE) as proc:
        pass
    proc.wait(timeout=10)


def case_ok_pipe_communicate():
    \"\"\"OK: stdout=PIPE then communicate().\"\"\"
    proc = subprocess.Popen(["ls"], stdout=subprocess.PIPE)
    proc.communicate(timeout=10)


def case_ok_devnull_wait():
    \"\"\"OK: stdout=DEVNULL then wait().\"\"\"
    proc = subprocess.Popen(["ls"], stdout=subprocess.DEVNULL)
    proc.wait(timeout=10)


def case_ok_no_pipe_wait():
    \"\"\"OK: no pipe keyword then wait().\"\"\"
    proc = subprocess.Popen(["ls"])
    proc.wait(timeout=10)


def case_ok_both_pipes_both_read():
    \"\"\"OK: both pipes read before wait().\"\"\"
    proc = subprocess.Popen(["ls"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    proc.stdout.read()
    proc.stderr.read()
    proc.wait(timeout=10)


def case_ok_both_pipes_helper_on_process():
    \"\"\"OK: both pipes, a read helper takes the process.\"\"\"
    proc = subprocess.Popen(["ls"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    read_helper_output(proc, 10.0)
    proc.wait(timeout=10)


def case_ok_both_pipes_both_iterated():
    \"\"\"OK: both pipes iterated before wait().\"\"\"
    proc = subprocess.Popen(["ls"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    for line in proc.stdout:
        pass
    for line in proc.stderr:
        pass
    proc.wait(timeout=10)


def case_ok_both_pipes_communicate_then_wait():
    \"\"\"OK: communicate() drains both pipes before wait().\"\"\"
    proc = subprocess.Popen(["ls"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, err = proc.communicate(timeout=10)
    proc.wait(timeout=10)


def case_ok_stderr_communicate_then_wait():
    \"\"\"OK: communicate() drains stderr before wait().\"\"\"
    proc = subprocess.Popen(["ls"], stderr=subprocess.PIPE)
    proc.communicate(timeout=10)
    proc.wait(timeout=10)


def case_ok_with_communicate_then_wait():
    \"\"\"OK: communicate() inside the with block before wait().\"\"\"
    with Popen(["ls"], stdout=PIPE) as proc:
        proc.communicate(timeout=10)
        proc.wait(timeout=10)
"""

SUBTEST_CLEANUP_FIXTURE = """# SPDX-License-Identifier: EUPL-1.2
\"\"\"Fixture functions for subtest-cleanup-outside-finally semgrep rule testing.\"\"\"

import shutil
from pathlib import Path

path = Path("tmp")
marker = Path("marker")


def case_flagged_unlink_after_assert(self):
    \"\"\"Flagged: assertion then path.unlink() in subTest body.\"\"\"
    with self.subTest("unlink"):
        self.assertEqual(1, 1)
        path.unlink()


def case_flagged_rmtree_after_assert(self):
    \"\"\"Flagged: assertion then shutil.rmtree(path) in subTest body.\"\"\"
    with self.subTest("rmtree"):
        self.assertTrue(True)
        shutil.rmtree(path)


def case_flagged_helper_assert_rmdir(self):
    \"\"\"Flagged: helper call self.assert_refused() then marker.rmdir().\"\"\"
    with self.subTest("rmdir"):
        self.assert_refused()
        marker.rmdir()


def case_flagged_conditional_cleanup_after_assert(self):
    \"\"\"Flagged: conditional cleanup after assertion in subTest.\"\"\"
    with self.subTest("conditional"):
        self.assert_refused()
        marker.rmdir() if marker.is_dir() else marker.unlink()


def case_ok_unlink_in_finally(self):
    \"\"\"OK: path.unlink() in finally block inside subTest.\"\"\"
    with self.subTest("unlink finally"):
        try:
            self.assertEqual(1, 1)
        finally:
            path.unlink()


def case_ok_rmtree_in_finally(self):
    \"\"\"OK: shutil.rmtree(path) in finally block inside subTest.\"\"\"
    with self.subTest("rmtree finally"):
        try:
            self.assertTrue(True)
        finally:
            shutil.rmtree(path)


def case_ok_rmdir_in_finally(self):
    \"\"\"OK: marker.rmdir() in finally block inside subTest.\"\"\"
    with self.subTest("rmdir finally"):
        try:
            self.assert_refused()
        finally:
            marker.rmdir()


def case_ok_conditional_cleanup_in_finally(self):
    \"\"\"OK: conditional cleanup in finally block inside subTest.\"\"\"
    with self.subTest("conditional finally"):
        try:
            self.assert_refused()
        finally:
            marker.rmdir() if marker.is_dir() else marker.unlink()


def case_ok_cleanup_before_assert(self):
    \"\"\"OK: cleanup before assertion (setup).\"\"\"
    with self.subTest("setup"):
        path.unlink()
        self.assertEqual(1, 1)


def case_ok_cleanup_after_with_block(self):
    \"\"\"OK: cleanup after with block ends.\"\"\"
    with self.subTest("after"):
        self.assertEqual(1, 1)
    path.unlink()
"""

BASE_EXCEPTION_HANDLER_FIXTURE = """# SPDX-License-Identifier: EUPL-1.2
\"\"\"Fixture functions for base-exception-handler-without-reraise semgrep rule testing.\"\"\"

failure = None


def case_flagged_base_exception_swallow():
    \"\"\"Flagged: except BaseException assigns without re-raise.\"\"\"
    global failure
    try:
        raise RuntimeError("boom")
    except BaseException as exc:
        failure = exc


def case_flagged_base_exception_record_return():
    \"\"\"Flagged: except BaseException records then returns instead of re-raising.\"\"\"
    global failure
    try:
        raise RuntimeError("boom")
    except BaseException as exc:
        failure = exc
        return


def case_flagged_base_exception_record_nested_raise():
    \"\"\"Flagged: except BaseException records then raises only under a nested block.\"\"\"
    try:
        raise RuntimeError("boom")
    except BaseException as exc:
        failure = exc
        if True:
            raise


def case_ok_base_exception_record_raise():
    \"\"\"OK: except BaseException records the exception then re-raises at the same indent.\"\"\"
    global failure
    try:
        raise RuntimeError("boom")
    except BaseException as exc:
        failure = exc
        raise


def case_ok_base_exception_append_raise():
    \"\"\"OK: except BaseException appends the exception then re-raises at the same indent.\"\"\"
    recorded: list[object] = []
    try:
        raise RuntimeError("boom")
    except BaseException as exc:
        recorded.append(exc)
        raise


def case_flagged_bare_except_swallow():
    \"\"\"Flagged: bare except assigns without re-raise.\"\"\"
    global failure
    try:
        raise RuntimeError("boom")
    except:
        failure = True


def case_ok_tuple_handler():
    \"\"\"OK: repository tuple defers until cleanup outside the handler.\"\"\"
    global failure
    try:
        raise RuntimeError("boom")
    except (Exception, KeyboardInterrupt, SystemExit) as exc:
        failure = exc


def case_ok_base_exception_reraise():
    \"\"\"OK: BaseException handler ends with a bare raise.\"\"\"
    try:
        raise RuntimeError("boom")
    except BaseException:
        raise


def case_ok_exception_handler():
    \"\"\"OK: Exception alone is not BaseException for CodeQL.\"\"\"
    try:
        raise RuntimeError("boom")
    except Exception as exc:
        failure = exc
"""

ASSERT_RAISES_BODY_FIXTURE = """# SPDX-License-Identifier: EUPL-1.2
\"\"\"Fixture functions for assert-raises-body-bare-raise semgrep rule testing.\"\"\"

import unittest
from contextlib import contextmanager


@contextmanager
def other_context():
    \"\"\"Secondary context manager for multi-with fixtures.\"\"\"
    yield


def case_flagged_assert_raises_bare_raise(self):
    \"\"\"Flagged: assertRaises body is only a raise statement.\"\"\"
    with self.assertRaises(RuntimeError):
        raise RuntimeError("planted")


def case_flagged_assert_raises_regex_bare_raise(self):
    \"\"\"Flagged: assertRaisesRegex body is only a raise statement.\"\"\"
    with self.assertRaisesRegex(RuntimeError, "planted"):
        raise RuntimeError("planted")


def case_flagged_multi_with_bare_raise(self):
    \"\"\"Flagged: combined with assertRaises as still uses a bare raise body.\"\"\"
    with other_context(), self.assertRaises(RuntimeError) as caught, other_context():
        raise RuntimeError("planted")


def _call_raise_runtime() -> None:
    \"\"\"Helper that raises for assertRaises bodies.\"\"\"
    raise RuntimeError("planted")


def case_ok_assert_raises_call(self):
    \"\"\"OK: assertRaises body calls a helper instead of bare raise.\"\"\"
    with self.assertRaises(RuntimeError):
        _call_raise_runtime()


def case_ok_if_before_raise(self):
    \"\"\"OK: raise after another statement inside an if.\"\"\"
    with self.assertRaises(RuntimeError):
        if True:
            self.assertTrue(True)
            raise RuntimeError("planted")
"""

TRY_FAIL_HANDLER_FIXTURE = """# SPDX-License-Identifier: EUPL-1.2
\"\"\"Fixture functions for try-fail-handler-then-read semgrep rule testing.\"\"\"


def parse(text):
    \"\"\"Parse text for the fixture cases.\"\"\"
    return int(text)


def case_flagged_one_name_read_after(self):
    \"\"\"Flagged: one name bound in the try body is read after the handler.\"\"\"
    try:
        value = parse(\"1\")
    except ValueError as error:
        self.fail(f\"unexpected ValueError: {error}\")
    self.assertEqual(value, 1)  # read


def case_flagged_two_names_read_after(self):
    \"\"\"Flagged: two names bound in the try body are both read after the handler.\"\"\"
    try:
        first = parse(\"1\")
        second = parse(\"2\")
    except ValueError as error:
        self.fail(f\"unexpected ValueError: {error}\")
    self.assertEqual(first, 1)  # read
    self.assertEqual(second, 2)  # read


def case_flagged_handler_without_name(self):
    \"\"\"Flagged: the handler has no as NAME and still ends with self.fail.\"\"\"
    try:
        value = parse(\"1\")
    except ValueError:
        self.fail(\"unexpected ValueError\")
    self.assertEqual(value, 1)  # read


def case_flagged_multiline_fail(self):
    \"\"\"Flagged: the self.fail call spans several lines after another statement.\"\"\"
    try:
        value = parse(\"1\")
    except ValueError as error:
        text = str(error)
        self.fail(
            f\"unexpected ValueError: {text}\",
        )
    self.assertEqual(value, 1)  # read


def case_flagged_subtest_loop(self):
    \"\"\"Flagged: the shape inside a for loop with a subTest block.\"\"\"
    for text in (\"1\", \"2\"):
        with self.subTest(text=text):
            try:
                actual = parse(text)
            except ValueError as error:
                self.fail(f\"unexpected ValueError: {error}\")
            self.assertEqual(actual, int(text))  # read


def case_flagged_read_in_fstring(self):
    \"\"\"Flagged: the name is read inside an f-string.\"\"\"
    try:
        value = parse(\"1\")
    except ValueError as error:
        self.fail(\"unexpected error\")
    self.log(f\"{value}\")  # read


def case_flagged_read_in_own_update(self):
    \"\"\"Flagged: the name is read while it is assigned again.\"\"\"
    try:
        value = parse(\"1\")
    except ValueError as error:
        self.fail(\"unexpected error\")
    value = value + 1  # read


def case_flagged_first_of_two_updates(self):
    \"\"\"Flagged: the first update reads the name, the second reads the new value.\"\"\"
    try:
        value = parse(\"1\")
    except ValueError as error:
        self.fail(\"unexpected error\")
    value = value + 1  # read
    value = value * 2


def case_flagged_annotated_name(self):
    \"\"\"Flagged: the try body binds the name with an annotation.\"\"\"
    try:
        value: int = parse(\"1\")
    except ValueError as error:
        self.fail(\"unexpected error\")
    self.assertEqual(value, 1)  # read


def case_flagged_exception_tuple(self):
    \"\"\"Flagged: the handler names several exceptions.\"\"\"
    try:
        value = parse(\"1\")
    except (KeyError, ValueError):
        self.fail(\"unexpected error\")
    self.assertEqual(value, 1)  # read


def case_flagged_exception_tuple_with_name(self):
    \"\"\"Flagged: the handler binds one of several exceptions.\"\"\"
    try:
        value = parse(\"1\")
    except (KeyError, ValueError) as error:
        self.fail(\"unexpected error\")
    self.assertEqual(value, 1)  # read


def case_flagged_bare_except(self):
    \"\"\"Flagged: the handler names no exception.\"\"\"
    try:
        value = parse(\"1\")
    except:
        self.fail(\"unexpected error\")
    self.assertEqual(value, 1)  # read


def case_flagged_tuple_targets(self):
    \"\"\"Flagged: the try body unpacks a value into names.\"\"\"
    try:
        value, other = parse(\"1\")
    except ValueError:
        self.fail(\"unexpected error\")
    self.assertEqual(value, 1)  # read
    self.assertEqual(other, 1)  # read


def case_flagged_nested_tuple_target(self):
    \"\"\"Flagged: the name sits in a tuple inside the target tuple.\"\"\"
    try:
        value, (deep, other) = parse(\"1\")
    except ValueError:
        self.fail(\"unexpected error\")
    self.assertEqual(deep, 1)  # read


def case_flagged_list_target(self):
    \"\"\"Flagged: the try body unpacks a value into a list of names.\"\"\"
    try:
        [value, other] = parse(\"1\")
    except ValueError:
        self.fail(\"unexpected error\")
    self.assertEqual(value, 1)  # read


def case_flagged_starred_targets(self):
    \"\"\"Flagged: a star collects the rest of the unpacked values.\"\"\"
    try:
        value, *other = parse(\"1\")
        *rest, last = parse(\"2\")
        [first, *more] = parse(\"3\")
        one, (two, *three) = parse(\"4\")
    except ValueError:
        self.fail(\"unexpected error\")
    self.assertEqual(value, 1)  # read
    self.assertEqual(other, 1)  # read
    self.assertEqual(rest, 1)  # read
    self.assertEqual(last, 1)  # read
    self.assertEqual(first, 1)  # read
    self.assertEqual(more, 1)  # read
    self.assertEqual(three, 1)  # read


def case_flagged_nested_list_targets(self):
    \"\"\"Flagged: the name sits in a list or tuple inside another target.\"\"\"
    try:
        [value, [deep, other]] = parse(\"1\")
        first, [second, third] = parse(\"2\")
        [one, (two, three)] = parse(\"3\")
    except ValueError:
        self.fail(\"unexpected error\")
    self.assertEqual(value, 1)  # read
    self.assertEqual(deep, 1)  # read
    self.assertEqual(other, 1)  # read
    self.assertEqual(second, 1)  # read
    self.assertEqual(two, 1)  # read


def case_flagged_chained_targets(self):
    \"\"\"Flagged: one statement assigns the same value to several names.\"\"\"
    try:
        value = other = third = parse(\"1\")
    except ValueError:
        self.fail(\"unexpected error\")
    self.assertEqual(value, 1)  # read
    self.assertEqual(other, 1)  # read
    self.assertEqual(third, 1)  # read


def case_flagged_inside_outer_try(self):
    \"\"\"Flagged: an outer try with the same handler shape surrounds the read.\"\"\"
    try:
        try:
            value = parse(\"1\")
        except ValueError:
            self.fail(\"inner\")
        self.assertEqual(value, 1)  # read
    except ValueError:
        self.fail(\"outer\")


def case_clean_attribute_target(self):
    \"\"\"Clean: attributes and items are no local names.\"\"\"
    try:
        self.value, self.box[\"key\"] = parse(\"1\")
    except ValueError:
        self.fail(\"unexpected error\")
    self.assertEqual(self.value, 1)


def case_clean_inner_read_inside_outer_try(self):
    \"\"\"Clean: the inner try body reads the name itself.\"\"\"
    try:
        try:
            value = parse(\"1\")
            self.assertEqual(value, 1)
        except ValueError:
            self.fail(\"inner\")
        self.assertTrue(True)
    except ValueError:
        self.fail(\"outer\")


def case_clean_reads_in_else(self):
    \"\"\"Clean: the reads sit in an else clause of the try.\"\"\"
    try:
        value = parse(\"1\")
    except ValueError as error:
        self.fail(f\"unexpected ValueError: {error}\")
    else:
        self.assertEqual(value, 1)


def case_clean_handler_raises(self):
    \"\"\"Clean: the handler ends with a raise statement.\"\"\"
    try:
        value = parse(\"1\")
    except ValueError as error:
        raise self.failureException(f\"unexpected ValueError: {error}\") from error
    self.assertEqual(value, 1)


def case_clean_handler_returns(self):
    \"\"\"Clean: the handler ends with a return statement.\"\"\"
    try:
        value = parse(\"1\")
    except ValueError:
        return
    self.assertEqual(value, 1)


def case_clean_name_not_read_after(self):
    \"\"\"Clean: the bound name is not read after the try statement.\"\"\"
    try:
        value = parse(\"1\")
        self.assertEqual(value, 1)
    except ValueError as error:
        self.fail(f\"unexpected ValueError: {error}\")
    self.assertTrue(True)


def case_clean_name_in_comment(self):
    \"\"\"Clean: only a comment names the bound name.\"\"\"
    try:
        value = parse(\"1\")
    except ValueError as error:
        self.fail(\"unexpected error\")
    self.assertTrue(True)  # value intentionally unused


def case_clean_name_in_string(self):
    \"\"\"Clean: only a string names the bound name.\"\"\"
    try:
        value = parse(\"1\")
    except ValueError as error:
        self.fail(\"unexpected error\")
    self.log(\"value\")


def case_clean_name_assigned_again(self):
    \"\"\"Clean: the bound name is written, never read.\"\"\"
    try:
        value = parse(\"1\")
    except ValueError as error:
        self.fail(\"unexpected error\")
    value = None


def case_clean_read_after_new_value(self):
    \"\"\"Clean: the read sees the value assigned after the try.\"\"\"
    try:
        value = parse(\"1\")
    except ValueError as error:
        self.fail(\"unexpected error\")
    value = None
    self.assertIsNone(value)


def case_clean_update_after_new_value(self):
    \"\"\"Clean: the update reads the value assigned after the try.\"\"\"
    try:
        value = parse(\"1\")
    except ValueError as error:
        self.fail(\"unexpected error\")
    value = 0
    self.log(\"reset\")
    value = value + 1


def case_clean_name_read_in_handler(self):
    \"\"\"Clean: only the handler reads the bound name.\"\"\"
    try:
        value = parse(\"1\")
        self.check(value)
    except ValueError:
        self.fail(f\"unexpected value: {value}\")
    self.assertTrue(True)


def case_clean_name_as_keyword_and_attribute(self):
    \"\"\"Clean: the name is a keyword argument and an attribute.\"\"\"
    try:
        value = parse(\"1\")
    except ValueError as error:
        self.fail(\"unexpected error\")
    self.log(value=1, other=self.value)


def case_clean_other_call(self):
    \"\"\"Clean: the handler ends with a call other than self.fail.\"\"\"
    try:
        value = parse(\"1\")
    except ValueError as error:
        self.skipTest(f\"unexpected ValueError: {error}\")
    self.assertEqual(value, 1)
"""

INHERITED_ATTRIBUTE_FIXTURE = """# SPDX-License-Identifier: EUPL-1.2
\"\"\"Fixture functions for subclass-init-overwrites-base-attribute testing.\"\"\"

from contextlib import nullcontext
from io import BytesIO


def case_flagged_assignment_after_super():
    \"\"\"Flag an assignment after calling super().__init__.\"\"\"
    class Base:
        def __init__(self):
            self.value = 0

    class Sub(Base):
        def __init__(self):
            super().__init__()
            self.value = 1


def case_flagged_assignment_before_super():
    \"\"\"Flag an assignment before calling super().__init__.\"\"\"
    class Base:
        def __init__(self):
            self.value = 0

    class Sub(Base):
        def __init__(self):
            self.value = 1
            super().__init__()


def case_flagged_explicit_base_init():
    \"\"\"Flag an assignment after an explicit base initializer call.\"\"\"
    class Base:
        def __init__(self, value):
            self.value = value

    class Sub(Base):
        def __init__(self):
            Base.__init__(self, 0)
            self.value = 1


def case_flagged_annotated_assignment():
    \"\"\"Flag annotated assignments in both initializers.\"\"\"
    class Base:
        def __init__(self):
            self.value: int = 0

    class Sub(Base):
        def __init__(self):
            super().__init__()
            self.value: int = 1


def case_flagged_assignment_in_if():
    \"\"\"Flag an assignment in an if after the initializer call.\"\"\"
    class Base:
        def __init__(self):
            self.value = 0

    class Sub(Base):
        def __init__(self, replace):
            super().__init__()
            if replace:
                self.value = 1


def case_flagged_assignment_in_for():
    \"\"\"Flag an assignment in a for loop before the initializer call.\"\"\"
    class Base:
        def __init__(self):
            self.value = 0

    class Sub(Base):
        def __init__(self):
            for value in (1,):
                self.value = value
            super().__init__()


def case_flagged_assignment_in_with():
    \"\"\"Flag an assignment in a with block after the initializer call.\"\"\"
    class Base:
        def __init__(self):
            self.value = 0

    class Sub(Base):
        def __init__(self):
            super().__init__()
            with nullcontext():
                self.value = 1


def case_flagged_assignment_in_try():
    \"\"\"Flag an assignment in a try block after the initializer call.\"\"\"
    class Base:
        def __init__(self):
            self.value = 0

    class Sub(Base):
        def __init__(self):
            super().__init__()
            try:
                self.value = 1
            finally:
                self.finished = True


def case_flagged_nested_base_assignment():
    \"\"\"Flag an overwrite of an attribute assigned inside a base initializer block.\"\"\"
    class Base:
        def __init__(self, initial):
            if initial:
                self.value = initial

    class Sub(Base):
        def __init__(self):
            super().__init__(1)
            self.value = 2


def case_flagged_base_second():
    \"\"\"Flag an overwrite when the assigning base is second in the base list.\"\"\"
    class Base:
        def __init__(self):
            self.value = 0

    class Mixin:
        pass

    class Sub(Mixin, Base):
        def __init__(self):
            super().__init__()
            self.value = 1


def case_flagged_blocking_log_process():
    \"\"\"Flag the stdout overwrite from pull request 408.\"\"\"
    class _BlockingStream(BytesIO):
        pass

    class FakeLogProcess:
        def __init__(self, raw: bytes, returncode: int = 0) -> None:
            \"\"\"Store the fake process output and return code.\"\"\"
            self.stdout = BytesIO(raw)
            self.status = returncode
            self.returncode: int | None = None

    class BlockingLogProcess(FakeLogProcess):
        def __init__(self) -> None:
            \"\"\"Provide a blocking stdout stream.\"\"\"
            super().__init__(b"")
            self.stdout = _BlockingStream()


def case_clean_different_attribute():
    \"\"\"Allow the subclass initializer to set a different attribute.\"\"\"
    class Base:
        def __init__(self):
            self.value = 0

    class Sub(Base):
        def __init__(self):
            super().__init__()
            self.other = 1


def case_clean_without_init_call():
    \"\"\"Allow the same attribute when the subclass calls no initializer.\"\"\"
    class Base:
        def __init__(self):
            self.value = 0

    class Sub(Base):
        def __init__(self):
            self.value = 1


def case_clean_nested_init_call():
    \"\"\"Require a top-level initializer call in the subclass initializer.\"\"\"
    class Base:
        def __init__(self):
            self.value = 0

    class Sub(Base):
        def __init__(self, initialize):
            if initialize:
                super().__init__()
            self.value = 1


def case_clean_base_assignment_in_other_method():
    \"\"\"Allow the same attribute when the base sets it outside its initializer.\"\"\"
    class Base:
        def __init__(self):
            self.other = 0

        def update(self):
            \"\"\"Set the base attribute outside its initializer.\"\"\"
            self.value = 0

    class Sub(Base):
        def __init__(self):
            super().__init__()
            self.value = 1


def case_clean_unrelated_class():
    \"\"\"Allow two unrelated classes to set the same attribute.\"\"\"
    class Base:
        def __init__(self):
            self.value = 0

    class Sub:
        def __init__(self):
            super().__init__()
            self.value = 1


def case_clean_attribute_read():
    \"\"\"Allow the subclass initializer to read the base attribute.\"\"\"
    class Base:
        def __init__(self):
            self.value = 0

    class Sub(Base):
        def __init__(self):
            super().__init__()
            self.other = self.value


def _base_in_other_function():
    \"\"\"Return a base class declared in a separate function.\"\"\"
    class Base:
        def __init__(self):
            self.value = 0

    return Base


def case_clean_classes_in_different_functions():
    \"\"\"Keep classes declared in different functions out of the same match.\"\"\"
    Base = _base_in_other_function()

    class Sub(Base):
        def __init__(self):
            super().__init__()
            self.value = 1
"""

NEGATED_STATUS_FIXTURE = (
    "#!/usr/bin/env bash\n"
    "# SPDX-"
    "License-Identifier: EUPL-1.2\n"
    "set -euo pipefail\n\n"
    "f() { return 77; }\n\n"
    "g() {\n"
    '  if ! out="$(f)"; then\n'
    "    rc=$?\n"
    '    echo "$rc"\n'
    "  fi\n"
    "  if ! f; then\n"
    "    local rc=$?\n"
    "  fi\n"
    "  if ! f; then rc=$?; fi\n"
    "  if ! f\n"
    "  then\n"
    "    rc=$?\n"
    "  fi\n"
    "  if ! f; then echo first\n"
    "  elif ! f; then rc=$?; fi\n"
    "  if f; then rc=0; else rc=$?; fi\n"
    "  f && rc=0 || rc=$?\n"
    "  # if ! f; then rc=$?; fi\n"
    '  echo "if ! f; then rc=$?"\n'
    "  if ! f; then :; fi; if f; then rc=$?; fi\n"
    "  if ! f 1; then # say why\n"
    "    rc=$?\n"
    "  fi\n"
    "  if ! f 2; then\n"
    "    # say why\n"
    "    rc=$?\n"
    "  fi\n"
    "  if ! f 3;\n"
    "  then\n"
    "    rc=$?\n"
    "  fi\n"
    "  if ! f 4; # say why\n"
    "  then rc=$?; fi\n"
    "  if ! grep -q '#' f; then\n"
    "    rc=$?\n"
    "  fi\n"
    "  if ! f 5; then # rc=$? is the negation\n"
    "    echo none\n"
    "  fi\n"
    "}\n"
)


WHOLE_LIST_SCAN_FIXTURE = """# SPDX-License-Identifier: EUPL-1.2
\"\"\"Fixture functions for whole-list-scan-per-item testing.\"\"\"

import re
from bisect import bisect_right

P = re.compile(r"`[^`]+`")
Q = re.compile(r"Never run[^.;]*")


def case_flagged_prefix_comprehension(text):
    \"\"\"Flag the pre-fix containment filter from pull request 417.\"\"\"
    clauses = list(Q.finditer(text))
    return [
        match
        for match in P.finditer(text)
        if not any(
            clause.start() <= match.start() and match.end() <= clause.end() for clause in clauses
        )
    ]


def case_flagged_for_loop_any(text):
    \"\"\"Flag a containment scan in a for statement.\"\"\"
    clauses = list(Q.finditer(text))
    outside = []
    for m in P.finditer(text):
        if any(c.start() <= m.start() and m.end() <= c.end() for c in clauses):
            continue
        outside.append(m)
    return outside


def case_flagged_all_with_spans(text):
    \"\"\"Flag an all scan over position pairs.\"\"\"
    spans = [m.span() for m in Q.finditer(text)]
    return [m for m in P.finditer(text) if all(not (s[0] <= m.start() < s[1]) for s in spans)]


def case_flagged_set_comprehension(text):
    \"\"\"Flag a containment scan in a set comprehension filter.\"\"\"
    clauses = list(Q.finditer(text))
    return {
        m for m in P.finditer(text)
        if not any(c.start() <= m.start() and m.end() <= c.end() for c in clauses)
    }


def case_flagged_generator_body(text):
    \"\"\"Flag a scan in the yielded expression of a generator.\"\"\"
    clauses = list(Q.finditer(text))
    return (any(c.span() == m.span() for c in clauses) for m in P.finditer(text))


def case_flagged_position_pairs(offsets, spans):
    \"\"\"Flag positional subscripts without requiring a match object.\"\"\"
    return [any(s[0] <= offset < s[1] for s in spans) for offset in offsets]


def case_clean_bisect(text):
    \"\"\"Use sorted clause ends to find the candidate containment interval.\"\"\"
    clauses = [m.span() for m in Q.finditer(text)]
    spans = list(P.finditer(text))
    if not clauses:
        return spans
    clause_ends = [end for _start, end in clauses]
    outside = []
    for m in spans:
        index = bisect_right(clause_ends, m.start())
        inside = (
            index < len(clauses)
            and clauses[index][0] <= m.start()
            and m.end() <= clauses[index][1]
        )
        if not inside:
            outside.append(m)
    return outside


def case_clean_ordered_pass(text):
    \"\"\"Advance one clause index as match positions increase.\"\"\"
    clauses = [m.span() for m in Q.finditer(text)]
    index = 0
    outside = []
    for m in P.finditer(text):
        while index < len(clauses) and clauses[index][1] <= m.start():
            index += 1
        inside = (
            index < len(clauses)
            and clauses[index][0] <= m.start()
            and m.end() <= clauses[index][1]
        )
        if not inside:
            outside.append(m)
    return outside


def case_clean_literal_words(text):
    \"\"\"Allow a small literal tuple of words.\"\"\"
    return [m for m in P.finditer(text) if any(m.group(0) == w for w in ("a", "b"))]


def case_clean_literal_positions(text):
    \"\"\"Allow a fixed-size literal position list.\"\"\"
    return [m for m in P.finditer(text) if any(m.start() == pos for pos in [0, 1])]


def case_clean_no_positions(items):
    \"\"\"Allow comparisons with no position access.\"\"\"
    names = ["a", "b"]
    return [x for x in items if any(x == y for y in names)]


def case_clean_no_outer_read(text):
    \"\"\"Allow an inner predicate that does not read the outer target.\"\"\"
    clauses = list(Q.finditer(text))
    for m in P.finditer(text):
        if any(c.start() > 0 for c in clauses):
            yield m


def case_clean_no_inner_read(matches, clauses):
    \"\"\"Allow a predicate that never reads the scanned item.\"\"\"
    return {m for m in matches if any(m.start() > 0 for c in clauses)}


def case_clean_shadowed_outer_target(matches, clauses):
    \"\"\"Allow a scan whose generator shadows the outer target.\"\"\"
    return [m for m in matches if any(m.start() > 0 for m in clauses)]


def case_clean_scan_in_outer_iterable(m, clauses, matches):
    \"\"\"Allow a scan evaluated once to choose the outer iterable.\"\"\"
    return [m for m in (matches if any(c.start() == m.start() for c in clauses) else ())]
"""

ARGPARSE_SEPARATED_HYPHEN_VALUE_FIXTURE = '''\
def case_flagged_call():
    """A separate dash-leading value is a positional call argument."""
    run("before", "--dependency-json", "-1=file", "after")


def case_flagged_define():
    """An uppercase define can look like an option without an equals sign."""
    run("--cflags", "-DFOO")


def case_flagged_include():
    """An attached include path looks like a separate option."""
    run("--cflags", "-I/usr/include")


def case_flagged_include_current_directory():
    """A dot after an uppercase letter can also look like an option."""
    run("--include", "-I.")


def case_flagged_list():
    """A dash-letter assignment is a separate list element."""
    return ["before", "--opt", "-DFOO=1", "after"]


def case_flagged_tuple():
    """A numeric prefix has a non-digit suffix in a tuple element."""
    return ("--opt", "-12suffix")


def case_flagged_leading_dot():
    """A leading-dot decimal prefix has a suffix in a list element."""
    return ["--opt", "-.5x"]


def case_flagged_decimal_suffix():
    """A decimal prefix has a suffix in a tuple element."""
    return ("--opt", "-1.5x")


def case_flagged_list_loop():
    """A list iteration passes the dash-leading value to a call."""
    for value in ["file", "-DFOO=1", "other"]:
        run("--opt", value)


def case_flagged_tuple_loop():
    """A tuple iteration passes the dash-leading value to a call."""
    for value in ("file", "-1=file"):
        run("--opt", value)


def case_clean_attached():
    """An attached dash-leading value occupies one argument."""
    run("--opt=-1=file")


def case_clean_negative_numbers():
    """Plain negative integers and decimals can be separate values."""
    run("--opt", "-1")
    run("--opt", "-12")
    run("--opt", "-1.5")


def case_clean_leading_dot():
    """A plain decimal can start with a dot."""
    run("--opt", "-.5")


def case_clean_define_with_space():
    """A space keeps multiple defines in one value."""
    run("--cflags", "-DFOO=1 -DBAR=2")


def case_clean_numeric_value_with_space():
    """A space keeps a numeric-prefixed list element a value."""
    return ["--opt", "-1=a b"]


def case_clean_short_flag():
    """A short flag can follow a long flag."""
    run("--name-only", "-z")


def case_clean_lowercase_switch():
    """A group of lowercase short switches can follow a long switch."""
    run("--quiet", "-rf")


def case_clean_uppercase_switch():
    """A lone uppercase letter can also be a short switch."""
    run("--opt", "-D")


def case_clean_git_switch_list():
    """A git diff context switch can follow a long switch in a list."""
    return ["--no-color", "-U0"]


def case_clean_git_switch_tuple():
    """Git diff context switches can appear in a tuple of tokens."""
    return ("--stat", "-U0", "-U3")


def case_clean_compiler_switch_call():
    """A compiler optimization switch can follow a long switch in a call."""
    run("--opt", "-O2")


def case_clean_single_dash():
    """A single dash can stand for standard input."""
    run("--input", "-")


def case_clean_loop_values():
    """Literal loop values without a dash can be separate arguments."""
    for value in ("file", "other"):
        run("--opt", value)


def case_clean_nonadjacent():
    """The dash-leading argument does not immediately follow the option."""
    run("--opt", "file", "-1=file")


def case_clean_unused_loop_value(inline):
    """The call does not receive the dash-leading loop variable."""
    for value in ("file", "-1=file"):
        run("--opt", inline)
'''


def _negated_status_expected_lines() -> set[int]:
    """Return expected 1-based line numbers flagged in NEGATED_STATUS_FIXTURE."""
    lines = NEGATED_STATUS_FIXTURE.splitlines()
    return {
        next(i for i, line in enumerate(lines, 1) if 'if ! out="$(f)"; then' in line),
        next(i for i, line in enumerate(lines, 1) if line.strip() == "if ! f; then"),
        next(i for i, line in enumerate(lines, 1) if line.strip() == "if ! f; then rc=$?; fi"),
        next(i for i, line in enumerate(lines, 1) if line.strip() == "if ! f"),
        next(i for i, line in enumerate(lines, 1) if line.strip() == "elif ! f; then rc=$?; fi"),
        next(i for i, line in enumerate(lines, 1) if line.strip() == "if ! f 1; then # say why"),
        next(i for i, line in enumerate(lines, 1) if line.strip() == "if ! f 2; then"),
        next(i for i, line in enumerate(lines, 1) if line.strip() == "if ! f 3;"),
        next(i for i, line in enumerate(lines, 1) if line.strip() == "if ! f 4; # say why"),
        next(i for i, line in enumerate(lines, 1) if line.strip() == "if ! grep -q '#' f; then"),
    }


def _find_enclosing_function(
    functions: list[ast.FunctionDef],
    lineno: int,
) -> str | None:
    """Find the name of the function enclosing the given line number."""
    limit = len(functions)
    for i in range(limit):
        fn = functions[i]
        end_line = fn.end_lineno if fn.end_lineno is not None else fn.lineno
        if fn.lineno <= lineno <= end_line:
            return fn.name
    return None


def _run_semgrep(
    fixture: Path,
    scratch: Path,
    config: Path | None = None,
    *,
    allow_errors: bool = False,
) -> dict:
    """Run semgrep scan on a fixture inside scratch with isolated TMPDIR; fail on a rule warning."""
    semgrep_bin = shutil.which("semgrep")
    if semgrep_bin is None:
        raise RuntimeError("semgrep executable not found on PATH")
    rules_path = ROOT / ".semgrep.yml" if config is None else config
    env = os.environ.copy()
    env["TMPDIR"] = str(scratch)
    env.setdefault("XDG_CONFIG_HOME", str(scratch))
    proc = subprocess.run(  # nosec B603 B607 - fixed semgrep argv, no shell, bounded timeout.
        [
            semgrep_bin,
            "scan",
            "--config",
            str(rules_path),
            "--json",
            "--metrics",
            "off",
            "--disable-version-check",
            str(fixture),
        ],
        cwd=scratch,
        env=env,
        timeout=300,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode not in (0, 1):
        raise RuntimeError(f"semgrep exited with code {proc.returncode}: {proc.stderr}")
    rule_warnings = RULE_WARNING_RE.findall(proc.stderr)
    if rule_warnings:
        raise RuntimeError(f"semgrep rule warnings for {rules_path.name}: {rule_warnings}")
    data: dict = json.loads(proc.stdout)
    if data.get("errors") and not allow_errors:
        raise RuntimeError(f"semgrep reported execution errors: {data['errors']}")
    scanned = data.get("paths", {}).get("scanned", [])
    if len(scanned) == 0:
        raise RuntimeError(f"Semgrep scanned 0 targets for fixture {fixture}")
    return data


def _expected_flagged(source: str) -> set[str]:
    """Derive expected function names starting with case_flagged_ from fixture source."""
    tree = ast.parse(source)
    expected: set[str] = set()
    limit = len(tree.body)
    for i in range(limit):
        node = tree.body[i]
        if isinstance(node, ast.FunctionDef) and node.name.startswith("case_flagged_"):
            expected.add(node.name)
    return expected


def _flagged_functions(
    results: list,
    source: str,
    rule_id: str = "oserror-swallowed-as-empty",
) -> set[str]:
    """Collect enclosing function names for matches of the specified semgrep rule."""
    tree = ast.parse(source)
    funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
    flagged: set[str] = set()
    limit = len(results)
    for i in range(limit):
        item = results[i]
        check_id = item.get("check_id", "")
        if check_id.endswith(rule_id):
            start_line = item["start"]["line"]
            enclosing = _find_enclosing_function(funcs, start_line)
            if enclosing is not None:
                flagged.add(enclosing)
    return flagged


def _flagged_in_fixture(source: str, rule_id: str) -> set[str]:
    """Scan fixture source in a temporary tests directory and return flagged function names."""
    with tempfile.TemporaryDirectory() as scratch_name:
        scratch_path = Path(scratch_name)
        tests_dir = scratch_path / "tests"
        tests_dir.mkdir(parents=True, exist_ok=True)
        fixture_file = tests_dir / "fixture.py"
        fixture_file.write_text(source, encoding="utf-8")
        data = _run_semgrep(fixture_file, scratch_path)
        return _flagged_functions(data.get("results", []), source, rule_id=rule_id)


def _should_run_semgrep_fixtures() -> bool:
    """Run fixtures when semgrep is required or available."""
    return os.environ.get("SEMGREP_FIXTURES_REQUIRED") == "1" or shutil.which("semgrep") is not None


def _pyyaml_available() -> bool:
    """Return whether PyYAML is available to this interpreter."""
    try:
        return importlib.util.find_spec("yaml") is not None
    except ValueError:
        return False


def _argparse_value_regex() -> str:
    """Read the value regex directly from the Semgrep rule."""
    yaml = importlib.import_module("yaml")
    config = yaml.safe_load((ROOT / ".semgrep.yml").read_text(encoding="utf-8"))
    rule = next(rule for rule in config["rules"] if rule["id"] == "argparse-separated-hyphen-value")
    filters = (
        pattern["metavariable-regex"]
        for pattern in rule["patterns"]
        if "metavariable-regex" in pattern
    )
    return next(entry["regex"] for entry in filters if entry["metavariable"] == "$VALUE")


def _argparse_accepts_value(parser: argparse.ArgumentParser, value: str) -> bool:
    """Check whether argparse consumes the separate argument as the option value."""
    try:
        return parser.parse_args(["--cflags", value]).cflags == value
    except (argparse.ArgumentError, SystemExit):
        return False


class SemgrepFixtureAvailabilityTest(unittest.TestCase):
    """Verify when the semgrep fixture classes run."""

    def test_pyyaml_available_when_spec_found(self) -> None:
        """Report PyYAML available when import discovery finds its spec."""
        spec = importlib.util.spec_from_loader("yaml", loader=None)
        with unittest.mock.patch.object(importlib.util, "find_spec", return_value=spec):
            self.assertTrue(_pyyaml_available())

    def test_pyyaml_unavailable_when_import_blocked(self) -> None:
        """Report PyYAML unavailable when its module cache entry blocks import."""
        with unittest.mock.patch.dict(sys.modules, {"yaml": None}):
            self.assertFalse(_pyyaml_available())

    def test_pyyaml_unavailable_when_spec_missing(self) -> None:
        """Report PyYAML unavailable when import discovery finds no spec."""
        with unittest.mock.patch.object(importlib.util, "find_spec", return_value=None):
            self.assertFalse(_pyyaml_available())

    def test_unset_switch_skips_when_semgrep_is_missing(self) -> None:
        """Skip fixtures when the switch is unset and semgrep is missing."""
        with (
            unittest.mock.patch.object(os, "environ", {}),
            unittest.mock.patch.object(shutil, "which", return_value=None),
        ):
            self.assertFalse(_should_run_semgrep_fixtures())

    def test_required_switch_runs_when_semgrep_is_missing(self) -> None:
        """Run fixtures when the switch requires semgrep and it is missing."""
        with (
            unittest.mock.patch.object(os, "environ", {"SEMGREP_FIXTURES_REQUIRED": "1"}),
            unittest.mock.patch.object(shutil, "which", return_value=None),
        ):
            self.assertTrue(_should_run_semgrep_fixtures())

    def test_required_switch_runs_when_semgrep_is_present(self) -> None:
        """Run fixtures when the switch requires semgrep and it is available."""
        with (
            unittest.mock.patch.object(os, "environ", {"SEMGREP_FIXTURES_REQUIRED": "1"}),
            unittest.mock.patch.object(shutil, "which", return_value="/fixture/bin/semgrep"),
        ):
            self.assertTrue(_should_run_semgrep_fixtures())

    def test_zero_switch_skips_when_semgrep_is_missing(self) -> None:
        """Treat zero as optional when semgrep is missing."""
        with (
            unittest.mock.patch.object(os, "environ", {"SEMGREP_FIXTURES_REQUIRED": "0"}),
            unittest.mock.patch.object(shutil, "which", return_value=None),
        ):
            self.assertFalse(_should_run_semgrep_fixtures())

    def test_unset_switch_runs_when_semgrep_is_present(self) -> None:
        """Run fixtures when semgrep is available and the switch is unset."""
        with (
            unittest.mock.patch.object(os, "environ", {}),
            unittest.mock.patch.object(shutil, "which", return_value="/fixture/bin/semgrep"),
        ):
            self.assertTrue(_should_run_semgrep_fixtures())


class SemgrepRulesTest(unittest.TestCase):
    """Verify repository semgrep rule behavior against test fixtures."""

    def setUp(self) -> None:
        """Require Semgrep for the scan fixtures."""
        standalone_test = self.test_argparse_value_regex_matches_argparse.__name__
        if not self.id().endswith(f".{standalone_test}") and not _should_run_semgrep_fixtures():
            self.skipTest("semgrep not installed; make semgrep needs it")

    def test_oserror_swallowed_as_empty_rule(self) -> None:
        """Rule oserror-swallowed-as-empty flags swallowed errors unless reported."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        scratch_path = Path(scratch.name)
        scripts_dir = scratch_path / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        fixture_file = scripts_dir / "fixture.py"
        fixture_file.write_text(FIXTURE_SOURCE, encoding="utf-8")

        data = _run_semgrep(fixture_file, scratch_path)
        flagged = _flagged_functions(data.get("results", []), FIXTURE_SOURCE)
        expected_flagged = {
            "case_flagged_oserror",
            "case_flagged_permission_error",
            "case_flagged_tuple_value_os",
            "case_flagged_tuple_fnf_permission",
            "case_flagged_fnf",
            "case_flagged_fnf_as_exc",
            "case_flagged_state_then_empty",
        }
        self.assertEqual(flagged, expected_flagged)

    def test_oserror_rule_skips_excluded_checkpoint(self) -> None:
        """Rule oserror-swallowed-as-empty skips excluded checkpoint helper."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        scratch_path = Path(scratch.name)
        target_dir = scratch_path / ".config" / "lefthook" / "scripts"
        target_dir.mkdir(parents=True, exist_ok=True)
        checkpoint_file = target_dir / "checkpoint.py"
        fixture_content = (
            "# SPDX-"
            "License-Identifier: EUPL-1.2\n"
            '"""Checkpoint fixture for exclusion testing."""\n\n'
            "def case_checkpoint_open():\n"
            '    """Deliberately swallowed FileNotFoundError returning empty string."""\n'
            "    try:\n"
            "        pass\n"
            "    except FileNotFoundError:\n"
            '        return ""\n'
        )
        checkpoint_file.write_text(fixture_content, encoding="utf-8")

        data = _run_semgrep(checkpoint_file, scratch_path)
        flagged = _flagged_functions(data.get("results", []), fixture_content)
        self.assertEqual(flagged, set())
        scanned = [Path(p).resolve() for p in data.get("paths", {}).get("scanned", [])]
        self.assertIn(checkpoint_file.resolve(), scanned)

    def test_negated_if_status_read_rule(self) -> None:
        """Rule flags negated if/elif status reads, not comments, strings or later statements."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        scratch_path = Path(scratch.name)
        scripts_dir = scratch_path / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        fixture_file = scripts_dir / "fixture.sh"
        fixture_file.write_text(NEGATED_STATUS_FIXTURE, encoding="utf-8")

        data = _run_semgrep(fixture_file, scratch_path)
        flagged_lines = {
            item["start"]["line"]
            for item in data.get("results", [])
            if item.get("check_id", "").endswith("negated-if-status-read")
        }
        expected_lines = _negated_status_expected_lines()
        self.assertEqual(flagged_lines, expected_lines)

    def test_negated_if_status_read_rule_covers_forgejo_script(self) -> None:
        """Rule negated-if-status-read scans ffmpeg-forgejo without extension."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        scratch_path = Path(scratch.name)
        scripts_dir = scratch_path / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        fixture_file = scripts_dir / "ffmpeg-forgejo"
        fixture_file.write_text(NEGATED_STATUS_FIXTURE, encoding="utf-8")

        data = _run_semgrep(fixture_file, scratch_path)
        flagged_lines = {
            item["start"]["line"]
            for item in data.get("results", [])
            if item.get("check_id", "").endswith("negated-if-status-read")
        }
        expected_lines = _negated_status_expected_lines()
        self.assertEqual(flagged_lines, expected_lines)
        scanned = [Path(p).resolve() for p in data.get("paths", {}).get("scanned", [])]
        self.assertIn(fixture_file.resolve(), scanned)

    def test_popen_pipe_wait_rule(self) -> None:
        """Rule popen-pipe-wait flags pipe wait without communicate."""
        self.assertEqual(
            _flagged_in_fixture(POPEN_PIPE_WAIT_FIXTURE, "popen-pipe-wait"),
            _expected_flagged(POPEN_PIPE_WAIT_FIXTURE),
        )

    def test_subtest_cleanup_outside_finally_rule(self) -> None:
        """Rule subtest-cleanup-outside-finally flags cleanup outside finally block."""
        self.assertEqual(
            _flagged_in_fixture(SUBTEST_CLEANUP_FIXTURE, "subtest-cleanup-outside-finally"),
            _expected_flagged(SUBTEST_CLEANUP_FIXTURE),
        )

    def test_base_exception_handler_without_reraise_rule(self) -> None:
        """Rule base-exception-handler-without-reraise flags swallowing BaseException."""
        self.assertEqual(
            _flagged_in_fixture(
                BASE_EXCEPTION_HANDLER_FIXTURE, "base-exception-handler-without-reraise"
            ),
            _expected_flagged(BASE_EXCEPTION_HANDLER_FIXTURE),
        )

    def test_base_exception_handler_rule_ignores_self_module(self) -> None:
        """Explicit scan of this module must not hit the fixture strings embedded here."""
        with tempfile.TemporaryDirectory() as scratch_name:
            scratch_path = Path(scratch_name)
            target = ROOT / "tests" / "test_semgrep_rules.py"
            data = _run_semgrep(target, scratch_path)
            hits = [
                item
                for item in data.get("results", [])
                if item.get("check_id", "").endswith("base-exception-handler-without-reraise")
            ]
            self.assertEqual(hits, [])

    def test_assert_raises_body_bare_raise_rule(self) -> None:
        """Rule assert-raises-body-bare-raise flags a with body that is only raise."""
        self.assertEqual(
            _flagged_in_fixture(ASSERT_RAISES_BODY_FIXTURE, "assert-raises-body-bare-raise"),
            _expected_flagged(ASSERT_RAISES_BODY_FIXTURE),
        )

    def test_try_fail_handler_then_read_rule(self) -> None:
        """Rule try-fail-handler-then-read flags each read after a handler ending in self.fail."""
        with tempfile.TemporaryDirectory() as scratch_name:
            fixture_file = Path(scratch_name) / "tests" / "fixture.py"
            fixture_file.parent.mkdir()
            fixture_file.write_text(TRY_FAIL_HANDLER_FIXTURE, encoding="utf-8")
            data = _run_semgrep(fixture_file, Path(scratch_name))
        flagged = {
            item["start"]["line"]
            for item in data.get("results", [])
            if item.get("check_id", "").endswith("try-fail-handler-then-read")
        }
        lines = TRY_FAIL_HANDLER_FIXTURE.splitlines()
        reads = {number for number, line in enumerate(lines, 1) if line.endswith("  # read")}
        self.assertEqual(flagged, reads)

    def test_subclass_init_overwrites_base_attribute_rule(self) -> None:
        """Flag subclass initializer writes that collide with base initializer writes."""
        self.assertEqual(
            _flagged_in_fixture(
                INHERITED_ATTRIBUTE_FIXTURE, "subclass-init-overwrites-base-attribute"
            ),
            _expected_flagged(INHERITED_ATTRIBUTE_FIXTURE),
        )

    def test_whole_list_scan_per_item_rule(self) -> None:
        """Flag whole-list position scans repeated for each outer item."""
        self.assertEqual(
            _flagged_in_fixture(WHOLE_LIST_SCAN_FIXTURE, "whole-list-scan-per-item"),
            _expected_flagged(WHOLE_LIST_SCAN_FIXTURE),
        )

    def test_argparse_separated_hyphen_value_rule(self) -> None:
        """Flag adjacent dash-leading values that argparse can mistake for options."""
        self.assertEqual(
            _flagged_in_fixture(
                ARGPARSE_SEPARATED_HYPHEN_VALUE_FIXTURE, "argparse-separated-hyphen-value"
            ),
            _expected_flagged(ARGPARSE_SEPARATED_HYPHEN_VALUE_FIXTURE),
        )

    def test_argparse_value_regex_matches_argparse(self) -> None:
        """Compare rule matches and argparse rejection on this Python version."""
        if not _pyyaml_available():
            self.skipTest(
                "PyYAML not installed; the series job installs it from requirements-dev.txt "
                "and runs this test"
            )
        regex = _argparse_value_regex()
        parser = argparse.ArgumentParser(exit_on_error=False)
        parser.add_argument("--cflags")
        for value, flagged, rejected_before_314, rejected_from_314 in ARGPARSE_VALUE_CASES:
            with self.subTest(value=value):
                self.assertEqual(re.search(regex, value) is not None, flagged)
                rejected = rejected_before_314 if sys.version_info < (3, 14) else rejected_from_314
                self.assertEqual(not _argparse_accepts_value(parser, value), rejected)

    def test_gate_scan_reaches_tests_folder(self) -> None:
        """The gate finds a planted dash-leading value in its default scan of tests/."""
        ignore_file = ROOT / ".semgrepignore"
        self.assertTrue(ignore_file.is_file(), f"Missing {ignore_file.name}")
        semgrep_bin = shutil.which("semgrep")
        self.assertIsNotNone(semgrep_bin, "semgrep executable not found on PATH")
        with tempfile.TemporaryDirectory() as scratch_name:
            scratch = Path(scratch_name)
            env = {
                key: value
                for key, value in isolated_git_environment().items()
                if not key.startswith("GIT_")
            }
            env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            init = subprocess.run(  # nosec B603 B607 - fixed git init in a temporary directory.
                ["git", "init"], cwd=scratch, env=env, timeout=30, capture_output=True, check=False
            )
            self.assertEqual(init.returncode, 0, init.stderr)

            script = Path("scripts/semgrep_scan.sh")
            (scratch / script.parent).mkdir()
            planted_path = scratch / "tests/test_planted.py"
            planted_path.parent.mkdir()
            for relative in (Path(".semgrep.yml"), Path(ignore_file.name), script):
                shutil.copyfile(ROOT / relative, scratch / relative)
            planted_path.write_text('run("--dependency-json", "-1=file")\n', encoding="utf-8")

            env.update(SEMGREP=str(semgrep_bin), TMPDIR=str(scratch), XDG_CONFIG_HOME=str(scratch))
            proc = subprocess.run(  # nosec B603 B607 - fixed scan script argv, bounded timeout.
                ["sh", str(script), "--json"],
                cwd=scratch,
                env=env,
                timeout=300,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 1, proc.stderr)
            self.assertFalse(RULE_WARNING_RE.search(proc.stderr), proc.stderr)
            data = json.loads(proc.stdout)
            flagged = {
                scratch / item["path"]
                for item in data.get("results", [])
                if item["check_id"].endswith("argparse-separated-hyphen-value")
            }
            self.assertIn(planted_path, flagged, proc.stdout)
            self.assertIn(
                planted_path, {scratch / path for path in data.get("paths", {}).get("scanned", [])}
            )

    def test_os_open_create_mode_wider_than_owner_rule(self) -> None:
        """Creation defaults and wide literal modes flag exactly the unsafe cases."""
        cases = {
            "case_flagged_default": "os.open(path, os.O_CREAT)",
            "case_flagged_644": "os.open(path, os.O_WRONLY | os.O_CREAT, 0o644)",
            "case_flagged_640": "os.open(path, os.O_CREAT | os.O_WRONLY, 0o640)",
            "case_flagged_666": "os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)",
            "case_flagged_777": "os.open(path, os.O_CREAT, 0o777)",
            "case_flagged_default_dir_fd": "os.open(path, os.O_CREAT, dir_fd=directory)",
            "case_flagged_keyword_mode": "os.open(path, os.O_CREAT, mode=0o644)",
            "case_flagged_keyword_flags": "os.open(path, flags=os.O_CREAT, mode=0o640)",
            "case_flagged_keyword_default": "os.open(path, flags=os.O_CREAT)",
            "case_flagged_other_execute": "os.open(path, os.O_CREAT, 0o601)",
            "case_flagged_group_execute": "os.open(path, os.O_CREAT, 0o610)",
            "case_flagged_decimal": "os.open(path, os.O_CREAT, 420)",
            "case_flagged_group_write": "os.open(path, os.O_CREAT, 0o620)",
            "case_flagged_other_write": "os.open(path, os.O_CREAT, 0o602)",
            "case_flagged_hex": "os.open(path, os.O_CREAT, 0x1A4)",
            "case_flagged_binary": "os.open(path, os.O_CREAT, 0b110100100)",
            "case_flagged_underscores": "os.open(path, os.O_CREAT, 0o6_4_4)",
            "case_ok_600": "os.open(path, os.O_CREAT, 0o600)",
            "case_ok_400": "os.open(path, os.O_CREAT, 0o400)",
            "case_ok_700": "os.open(path, os.O_CREAT, mode=0o700)",
            "case_ok_zero": "os.open(path, os.O_CREAT, 0)",
            "case_ok_no_create": "os.open(path, os.O_RDONLY)",
            "case_ok_wide_without_create": "os.open(path, os.O_WRONLY | os.O_EXCL, 0o666)",
            "case_ok_dynamic_mode": "os.open(path, os.O_CREAT, mode)",
            "case_ok_other_open": "other.open(path, os.O_CREAT, 0o777)",
            "case_ok_builtin_open": "open(path, os.O_CREAT, 0o777)",
        }
        functions = [
            f'def {name}(path, mode):\n    """Exercise one mode boundary."""\n    return {call}\n'
            for name, call in cases.items()
        ]
        source = "import os\n\n" + "\n".join(functions)
        expected = {
            "case_flagged_default",
            "case_flagged_644",
            "case_flagged_640",
            "case_flagged_666",
            "case_flagged_777",
            "case_flagged_default_dir_fd",
            "case_flagged_keyword_mode",
            "case_flagged_keyword_flags",
            "case_flagged_keyword_default",
            "case_flagged_other_execute",
            "case_flagged_group_execute",
            "case_flagged_decimal",
            "case_flagged_group_write",
            "case_flagged_other_write",
            "case_flagged_hex",
            "case_flagged_binary",
            "case_flagged_underscores",
        }
        self.assertEqual(
            _flagged_in_fixture(source, "os-open-create-mode-wider-than-owner"), expected
        )


FFMPEG_C_DECLARATIONS = (
    "typedef struct SessionHandle { int ready; } SessionHandle;\n"
    "int ff_rtsp_connect(SessionHandle *handle);\n"
    "void ff_rtsp_close_streams(SessionHandle *handle);\n"
    "void ff_rtsp_close_connections(SessionHandle *handle);\n"
    "void ff_network_close(void);\n"
    "int start_recording_step(SessionHandle *handle);\n\n"
)

FFMPEG_PLANTED_WRITE_HEADER = (
    FFMPEG_C_DECLARATIONS
    + "static int mux_write_header(SessionHandle *handle)\n"
    + "{\n"
    + "    int status = ff_rtsp_connect(handle);\n"
    + "    if (status < 0)\n"
    + "        return status;\n"
    + "    status = start_recording_step(handle);\n"
    + "    if (status < 0) {\n"
    + "        ff_rtsp_close_streams(handle);\n"
    + "        ff_rtsp_close_connections(handle);\n"
    + "        return status;\n"
    + "    }\n"
    + "    return 0;\n"
    + "}\n"
)


def _scan_ffmpeg_c(source: str) -> list[dict]:
    """Scan synthetic C source with .semgrep-ffmpeg.yml and return its result entries."""
    with tempfile.TemporaryDirectory() as scratch_name:
        scratch_path = Path(scratch_name)
        fixture_file = scratch_path / "fixture.c"
        fixture_file.write_text(source, encoding="utf-8")
        data = _run_semgrep(fixture_file, scratch_path, config=ROOT / ".semgrep-ffmpeg.yml")
        return list(data.get("results", []))


class FfmpegRuleIdTest(unittest.TestCase):
    """upstream_lint keeps the check_id text after its last dot, so rule ids carry no dot."""

    def test_rule_ids_carry_no_dot(self) -> None:
        """Every id key in .semgrep-ffmpeg.yml exists and contains no dot."""
        text = upstream_lint.SEMGREP_FFMPEG_RULES.read_text(encoding="utf-8")
        ids = re.findall(r"^\s*(?:-\s*)?id:\s*(\S+)", text, re.MULTILINE)
        self.assertTrue(ids, "no id key read from .semgrep-ffmpeg.yml")
        self.assertEqual([rule_id for rule_id in ids if "." in rule_id], [])


@unittest.skipUnless(_should_run_semgrep_fixtures(), "semgrep not installed; make semgrep needs it")
class FfmpegSemgrepRulesTest(unittest.TestCase):
    """Verify .semgrep-ffmpeg.yml C rules against synthetic FFmpeg call fixtures."""

    def test_planted_write_header_missing_network_close_flagged(self) -> None:
        """Planted connect-then-close failure without ff_network_close flags the close line."""
        results = _scan_ffmpeg_c(FFMPEG_PLANTED_WRITE_HEADER)
        close_line = next(
            index
            for index, line in enumerate(FFMPEG_PLANTED_WRITE_HEADER.splitlines(), 1)
            if "ff_rtsp_close_connections(handle);" in line
        )
        self.assertEqual(len(results), 1)
        self.assertTrue(
            results[0]["check_id"].endswith("ffmpeg-rtsp-connect-failure-without-network-close")
        )
        self.assertEqual(results[0]["start"]["line"], close_line)

    def test_write_header_with_network_close_passes(self) -> None:
        """Calling ff_network_close between ff_rtsp_close_connections and return passes."""
        fixed = FFMPEG_PLANTED_WRITE_HEADER.replace(
            "        ff_rtsp_close_connections(handle);\n        return status;\n",
            "        ff_rtsp_close_connections(handle);\n"
            "        ff_network_close();\n"
            "        return status;\n",
        )
        self.assertEqual(_scan_ffmpeg_c(fixed), [])

    def test_close_function_with_network_close_passes(self) -> None:
        """A close function calling ff_rtsp_close_connections then ff_network_close passes."""
        source = (
            FFMPEG_C_DECLARATIONS
            + "static int mux_close(SessionHandle *handle)\n"
            + "{\n"
            + "    ff_rtsp_close_streams(handle);\n"
            + "    ff_rtsp_close_connections(handle);\n"
            + "    ff_network_close();\n"
            + "    return 0;\n"
            + "}\n"
        )
        self.assertEqual(_scan_ffmpeg_c(source), [])

    def test_close_connections_without_rtsp_connect_passes(self) -> None:
        """A function without ff_rtsp_connect that closes connections and returns passes."""
        source = (
            FFMPEG_C_DECLARATIONS
            + "static int drop_connections_only(SessionHandle *handle)\n"
            + "{\n"
            + "    ff_rtsp_close_connections(handle);\n"
            + "    return -1;\n"
            + "}\n"
        )
        self.assertEqual(_scan_ffmpeg_c(source), [])

    def test_partial_parsing_c_source_still_matches_and_parses(self) -> None:
        """Real Semgrep PartialParsing JSON and findings pass upstream_lint's allow-list."""
        partial_fn = "void unparsed_fn(void)\n{\n    int broken = ;\n}\n\n"
        source = partial_fn + FFMPEG_PLANTED_WRITE_HEADER
        with tempfile.TemporaryDirectory() as scratch_name:
            scratch_path = Path(scratch_name)
            fixture_file = scratch_path / "partial.c"
            fixture_file.write_text(source, encoding="utf-8")
            data = _run_semgrep(
                fixture_file,
                scratch_path,
                config=ROOT / ".semgrep-ffmpeg.yml",
                allow_errors=True,
            )
            json_out = scratch_path / "out.json"
            json_out.write_text(json.dumps(data), encoding="utf-8")
            parsed = upstream_lint._read_semgrep_json(json_out)
        self.assertTrue(data.get("errors"), data)
        self.assertIsNotNone(parsed, data.get("errors"))
        matches, partial_paths = parsed or ([], [])
        self.assertEqual(len(matches), 1)
        self.assertEqual(len(partial_paths), len(data["errors"]))
