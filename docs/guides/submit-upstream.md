# Prepare a pull request for FFmpeg

## Variant sweep

Before pushing or opening a pull request, scan the committed fix and callers of its targets:

```bash
# Fetch the upstream base so both master and topic resolve as local refs:
git -C /path/to/FFmpeg fetch origin master:master
# A shallow clone needs enough history for the merge base; deepen it if merge-base fails:
git -C /path/to/FFmpeg fetch --unshallow origin  # or: fetch --deepen=<commits> origin
# Sweep from the merge base so upstream-only changes are excluded:
python3 scripts/variant_sweep.py -C /path/to/FFmpeg --class unchecked-return \
  "$(git -C /path/to/FFmpeg merge-base master topic)" topic -o sweep.md
```

The report records full base and head commit IDs. Targets combine callees whose return values appear in recognized error checks on added lines with functions whose bodies contain added lines. The scan covers touched C/header files and C files in the head revision mentioning those targets. It reports discarded calls and checks that normalize an error to `-1` or an `AVERROR_` value. Explicit `(void)` calls are intentional and excluded. This lexical scan supports review; inspect the surrounding control flow when deciding each row.

`--class all` adds the state-advance, doc-claims, vulkan-features, port-parity and sibling-site tables and one question per recurring review class from [.config/upstream-review-classes.yaml](https://github.com/vidiko/ffmpeg-patches/blob/main/.config/upstream-review-classes.yaml); `ffmpeg-forgejo` accepts only that full report. The sibling-site table lists each place in a touched C or header file that still holds the pre-image of a changed hunk unchanged: its removed lines with two non-blank lines of context on each side, whitespace collapsed, at least 40 characters long. A fix applied to one of two copies therefore lists the other ([scripts/sweep_sibling_site.py](https://github.com/vidiko/ffmpeg-patches/blob/main/scripts/sweep_sibling_site.py), [tests/test_sweep_sibling_site.py](https://github.com/vidiko/ffmpeg-patches/blob/main/tests/test_sweep_sibling_site.py)).

Replace every `TODO` disposition with one of:

- `fold`: same bug class and same file as the fix; fold the correction into this pull request.
- `follow-up: <reproducer path>`: otherwise, record the ancestor reproducer path in the evidence and track the correction separately.
- `no-variant: <reason>`: the row is not a variant of the fixed bug, for example an error check that predates the series and already handles the error; state the reason and keep the analysis in the evidence.

Keep the PR body unchanged unless a variant is folded into the fix. After folding, regenerate the report for the new head and review its rows again. A report with no findings ends with `no hits`.

Pass the reviewed report before positional arguments to both commands (run these inside the FFmpeg clone):

```bash
/path/to/ffmpeg-patches/scripts/ffmpeg-forgejo push --sweep /path/to/sweep.md topic
/path/to/ffmpeg-patches/scripts/ffmpeg-forgejo pr --sweep /path/to/sweep.md topic "Fix title" /path/to/body.md
```

Both commands refuse a missing report, a head that differs from the local branch, or an unresolved or unknown disposition before contacting the forge or pushing. `--sweep` may be interleaved with `--lease` on `push` or `--overlap-ok` on `pr`. `ffmpeg-forgejo overlap [--overlap-ok <number>]... <branch>` lists every own open pull sharing a file with the branch diff against the fetched base (exit 77 when any, 0 when none, 1 when not proven). The base is fetched into a private ref (the caller's FETCH_HEAD is untouched), the own open pulls are listed oldest first and listed again after the file checks (up to 3 rounds; unequal listings exit 1), and every shared path of each pull is printed.

Both commands also exit 74 when the helper is not `scripts/ffmpeg-forgejo` of a Git checkout, run directly or through a symlink, so an installed copy that predates a newer check cannot push or open a pull request. Install the helper as a symlink to the repository script; `make doctor` checks the installation.

## Waive a lint finding

`scripts/upstream_lint.py` accepts two kinds of exception:

- `--c-rule-reason` waives findings only.
- `--c-rule-unread-waiver` names one file the C rules could not read. It takes a JSON object and may be given more than once:

```bash
--c-rule-unread-waiver '{"path":"libavformat/rtspenc.c","rule":"c-rules-unread","reason":"touched lines checked by hand","category":"C","entered":"2026-11-19"}'
```

The object has exactly the keys `path`, `rule`, `reason`, `category` and `entered`, and optionally `expires`. Dates are written as YYYY-MM-DD.

| Category | Lives for |
| :--- | :--- |
| A | 1 to 90 days, `expires` is required |
| B | 3 days |
| C | 10 days |
| D | 120 days |

- A waiver is valid through its expiry day. An unused waiver fails the run.
- The report prints one line per unread file, sorted by path, with control characters escaped.
- An error message shows at most 160 characters of a wrong value and marks the cut with `...`.
- One JSON argument may hold at most 65536 characters. That is enough for a 4096-character path and a 1024-character reason with every character escaped.

## Forge settings

The forge helper scripts share configuration through environment variables, implemented in [scripts/forge_settings.py](https://github.com/vidiko/ffmpeg-patches/blob/main/scripts/forge_settings.py) and verified by [tests/test_forge_settings.py](https://github.com/vidiko/ffmpeg-patches/blob/main/tests/test_forge_settings.py):

- `FFMPEG_FORGEJO_HOST`: forge URL (default: `https://code.ffmpeg.org`).
- `FFMPEG_FORGEJO_REPO`: repository path (default: `FFmpeg/FFmpeg`).
- `FFMPEG_FORGEJO_BOT_REVIEWER`: bot reviewer login (default: `Forgejo_Fairy`).
- `FFMPEG_FORGEJO_PULL_PAGE`: pulls per list page, 1 to 50 (default: 10), or fewer when the forge limit is lower. Small pages answer when the forge is slow. `scripts/ffmpeg-forgejo` reads a list that is not empty until two reads in a row agree, or the command refuses; its limit is 950 pulls in total, rounded up to a full page. The setting also applies to `scripts/fairy_unanswered.py` and `scripts/upstream_conflicts.py`, whose limit is 200 pulls, rounded up to a full page; they read a list of a full page or more twice and stop with an error when the reads differ. `scripts/upstream_links.py` reads the list of all recently updated pulls with it; its limit stays 1000 pulls at every page size.
- `FFMPEG_FORGEJO_PULL_RETRY_PAUSE`: seconds before `scripts/ffmpeg-forgejo` repeats an unread list page once, 0 to 999 (default: 10).
- `FFMPEG_FORGEJO_LOGIN`: user login on the forge; when unset, discovered from `/user` with the keyring token.
