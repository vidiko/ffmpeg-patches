# Checks

`series.yml` always runs the series check, lint and unit tests on pull requests. Its `scope` job compares the pull request head with its merge base: `ffmpeg` selects the pinned-base apply, regeneration, clang-tidy, build, FATE, coverage and warning gates; `parity` selects the GPU parity step within that job; `macos` selects the Metal build and warning gate and runs for every change to the patches, `series.txt`, `base.env` or the gate itself, because that job refuses clang warnings in every file the series changes. Both heavy jobs always start, so they stay required checks; outside the scope of a change they skip every step, so a docs-only change finishes them in seconds. When the `scope` job itself fails, both heavy jobs run in full, and the `scope` job is a required check of its own. Pushes to `main` and release calls run the full set (`scope --full`); draft pull requests still fail the check job until marked ready for review.

The checks cover:

- `make test`: series check, ruff, mutable defaults and the unit tests of
  `scripts/series.py`, which run in `UNIT_JOBS` worker processes (default 4),
  one test module per task, through unittest-parallel. The unit-test run fails
  when it leaves files in its temporary directory (`scripts/tmp_leak_guard.py`).
- REUSE compliance runs in the [REUSE workflow](https://github.com/vidiko/ffmpeg-patches/blob/main/.github/workflows/reuse.yml); the local `reuse-lint` hook in `lefthook.yml` runs `reuse lint` when REUSE 6.x is installed.
- `python3 scripts/lint_mutable_defaults.py` (also `make lint-mutable-defaults`): Pylint checks Python sources for `dangerous-default-value` (W0102), including defaults bound to identifiers that ruff B006 misses. The script's `PYLINT_VERSION` pins Pylint; it uses that exact version on PATH or fetches it with `uvx`.
- `python3 scripts/lint_cached_state.py` (also `make lint-cached-state`) flags attributes that cached instances change unless a reset method clears them and code outside the class calls that method.
- `make comment-blocks` (run by `make verify-all`, via `scripts/comment_blocks.py`) and `python3 scripts/comment_blocks.py range --tree <FFmpeg tree> --base <rev>` for an upstream branch: fails added plain comment blocks over 3 lines and doxygen (`/**`) blocks over 6 lines in upstream-bound patches. A block is a maximal run of consecutive added comment-only lines starting with `//` or `/*` or continuing an open `/* ... */` comment from the same run; licence headers (starting at line 1 or containing `This file is part of FFmpeg` or `SPDX-License-Identifier`) are exempt, and unchanged long comments of existing patches pass until edited.
- `make filter-deps FILTER_DEPS_TREE=<FFmpeg tree>`: scans filter source calls against configure declarations and conditional library link edges. The nightly [FFmpeg master workflow](https://github.com/vidiko/ffmpeg-patches/blob/main/.github/workflows/master.yml) runs the same check with `--warn-file`: a gap, an expired exception or a stale one is a warning there, and only a failure of the check itself is red.
- inside the series check: every patch with an upstream link has a record
  in `upstream-contributions.json` with a matching state, and the table in
  `README.md` equals the one generated from the records. The check does not
  ask the forge; the `checked` date says when the states were read
- apply on the pinned release, byte-identical regeneration, an FFmpeg build
  with the GPL components, Vulkan, NVENC, VAAPI and QSV (libvpl) enabled and the FATE tests
  that need no samples
- a coverage gate: every C file the series changes must appear as compiled
  (`CC` line) in the build log, so a file in a component the configuration
  leaves out fails the run instead of passing the warning gate unseen;
  included `*_template.c` files are not checked, and zero checked files fail
- a warning gate: any compiler warning in a file the series changes fails
  the run; warnings elsewhere in FFmpeg are counted in the summary. On a
  tree that applies the series to another upstream commit, such as FFmpeg
  master, `series.py warnings TREE LOG --base <commit>` names that commit,
  so upstream changes are not counted as the series' own
- a function-length gate (HISS-04): no patch makes a C function longer than
  60 lines without a live exception in that patch's `.toml` sidecar. CI runs
  it on every push to main and every release run; on a non-draft pull request
  only when `scripts/series.py scope` selects ffmpeg work. Draft or out-of-scope
  pull requests skip it. It needs the series applied to an FFmpeg checkout,
  so `make verify-all` runs it only when `FFMPEG_TREE` names one and otherwise
  skips it with a notice. Run it before pushing a patch change, with
  `make verify-all FFMPEG_TREE=<applied tree>` or the gate on its own,
  `make lengths FFMPEG_TREE=<applied tree>`

A nightly run applies the series onto FFmpeg master with
`series.py apply TREE --master-forms https://code.ffmpeg.org/FFmpeg/FFmpeg.git`.
It fetches each recorded `master_form` and applies that PR diff instead of
the pinned-release patch. A master form that conflicts only in
`libavfilter/Makefile`, where each conflict region adds lines after the same
base line and changes none, is merged keeping the lines of both sides
(`UNION_MERGE_PATHS` in `scripts/series.py`); the run names the file and the
hunk count on stderr and in the commit message. A conflict in any other file,
a deleted or mode-changed file, or a region that changes base lines still
reports the patch as a conflict, with its reason on stderr. A pull request
that carries several patches records
its master_form on the last of them; the earlier ones report in-master-form
and are included only if that form applies. A recorded `upstream_commit`
that is an ancestor of the tested master reports the patch as upstream without
applying it; a missing commit fails the run because its history cannot be
checked. In a shallow tree, a recorded `upstream_commit` that is present but
not an ancestor of the tested master also fails the run, because the shallow
boundary can hide its ancestry; reset the tree to the commit the run started
from, fetch the full history and rerun, because the run has already committed
the earlier patches.
A `release_only` patch is reported as `release-only` and not applied.
Other patches use the series form. The run reports drop candidates and
fails on any conflict or tool error. Applying without `--master-forms`,
including consumer and CI runs with `--expect-base`, uses only the
pinned-release patches and ignores these metadata keys.

A daily run (`upstream.yml`) reads every pull request in
`upstream-contributions.json` from code.ffmpeg.org and fails when its state,
title, base branch, merge instant or merge commit no longer matches the
record. Update the record, regenerate the table and bump `checked`.

`consumers.yml` applies the series on the pinned base, then the patch stacks
of vidiko/vmafx and vidiko/pelorus (`ffmpeg-patches/series.txt` on their
default branches) on top, with `git am --3way` as their builds do. It runs
on every pull request, on `main` and nightly, and fails when a stack no
longer applies, so a series change that breaks a consumer shows before a
release carries it. It applies only; the consumers build in their own
repositories.

A consumer patch reports `handed-over` only when a series patch's `.toml`
declares that consumer and its added lines contain every consumer added-line
run at the same file path, while the consumer's known `--pin NAME=TAG` does
not yet contain that series patch (`--series-dir` defaults to this repository).
The gate warns that the consumer must drop the patch on its next pin bump
and continues its stack; a missing pin, an expired handover, or incomplete
coverage still fails, and an unknown tag is a tool error.

## GPU parity in CI

The hosted runners have no GPU. The pinned-base job of `series.yml` runs the
GPU filters on Mesa software devices instead: lavapipe for Vulkan and rusticl
on llvmpipe for OpenCL. The step fails when FFmpeg opens another device, when
a device case is skipped, or when a GPU filter leaves the CPU filter's output:

| Tests | Filters | Bound |
| --- | --- | --- |
| `tests/test_hqdn3d_vulkan.py`, `tests/test_hqdn3d_opencl.py` | `hqdn3d_vulkan`, `hqdn3d_opencl` | the samples of `hqdn3d` ([ADR-0004](../adr/0004-hqdn3d-on-the-gpu.md)) |
| `tests/test_tonemap_vulkan.py`, `tests/test_tonemap_opencl.py` | `tonemap_vulkan`, `tonemap_opencl` (0014, 0017, 0019, 0021, 0030, 0034) | one 8-bit code value of `tonemap=bt2408_hable`, with and without peak detection; a software conversion after `tonemap_opencl` keeps its output matrix (0014); `tonemap_opencl` follows frames that change their properties (0030) |

Each test file also holds a planted wrong case that the comparison must refuse.

Two gaps remain:

- `hqdn3d_cuda` (`tests/test_hqdn3d_cuda.py`) needs an NVIDIA device, and
  CUDA has no software device, so CI does not run it. It runs where an NVIDIA
  GPU is present, with `CUDA_FFMPEG` and `CUDA_DEVICE` set.
- The Metal (VideoToolbox) filters are built and checked for warnings on the
  macOS job, but their output is not compared with the CPU filters until an
  Apple host can run the parity tests.
