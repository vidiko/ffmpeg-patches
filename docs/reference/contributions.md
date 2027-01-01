# Upstream contribution records

A pull request against a release branch is a backport. It reaches a pinned
base with the first release cut from that branch after the merge.

The same facts are in
[`upstream-contributions.json`](https://github.com/vidiko/ffmpeg-patches/blob/main/upstream-contributions.json), one object
per pull request, for other pages to read. Its `patch` field is a string of
patch filenames separated by a comma and a space, or an empty string when
the series carries none. Every named patch must link to that pull request
and match its state.
The [contribution table](https://vidiko.github.io/ffmpeg-patches/reference/upstream/)
lists the series numbers of those patches
and is generated from that file:
edit the file, then run `python3 scripts/series.py contributions --write`.
The pre-commit hook also regenerates and stages `README.md` whenever
`upstream-contributions.json` is staged.

Run `python3 scripts/upstream_drift.py` to compare recorded fields and
`master_form` commits with the FFmpeg forge. Add `--fix` to update changed
fields, set the checked date to today in UTC and regenerate the table.
`--fix` also moves the status of each linked patch sidecar to the repaired
state (submitted, merged with `upstream_commit`, rejected) and drops a
`master_form` that the new status no longer allows.
The inserted `upstream_commit` is the forge's merge commit, which is the
master commit only when the PR targets master. For a release-targeted PR,
replace it by hand with the master commit, or use `release_only` without
`upstream_commit` if no single master form exists.
Unchanged files keep their bytes and checked date. The README table is checked
even when the forge records match; `--fix` repairs a stale table without changing
the checked date. Concurrent edits detected before writing abort the repair
without changing any files. A merged or closed
`covered_by` pull request still needs human review before dropping its patch;
`--fix` reports it and exits 1. Tool errors exit 2; if `--fix` writes its
repairs but cannot remove the sibling manifest lock, it prints the `fixed:`
lines, reports the `leftover:` lock on standard error and exits 3.

The daily upstream workflow runs `--fix` with read-only repository permissions.
Changes appear in its job summary and the `upstream-drift` artifact as
`upstream-drift.patch`; the job fails whenever changes need review or drift
remains. Apply the downloaded patch with `git apply upstream-drift.patch`,
review it and submit the update through the usual pull request process.

Run `python3 scripts/upstream_conflicts.py` to list your open pull requests
that the FFmpeg forge marks as unmergeable. It prints one line per pull and
exits 1 when it finds any. The live scan filters by the configured login and
reads until an empty page. It asks for 10 pulls per page, which the forge still
answers when a page of 50 times out; `FFMPEG_FORGEJO_PULL_PAGE` changes the
size (1 to 50). A page without an answer after 60 s is tried once more after
10 s. If it stays unread, or if more than 200 pulls (rounded up to a full page)
are open, the scan exits 2 and prints no pull. A full first page or multiple
nonempty pages trigger a second read. The scan exits 2 if the reads differ in pull number, `mergeable`, `head.ref`, URL or
poster, if a pull appears twice in one read, or if a settings or network
error occurs. `--from-json FILE` requires `FFMPEG_FORGEJO_LOGIN` and reads the
saved listing from a regular file of at most 16 MiB without network or keyring
access. A pull read right after a push can transiently report `mergeable` as
false while the forge still checks it, so rerun before rebasing. The upstream
conflicts workflow (`upstream-conflicts.yml`) runs this check every six hours
and on demand with `FFMPEG_FORGEJO_LOGIN` from the repository variable.
The check names the pulls to rebase on exit 1 and prints an error on exit 2.

Run `python3 scripts/upstream_conflicts.py --unrecorded` to list your open
pull requests without a matching row in state `open` in
`upstream-contributions.json`. Use `--manifest FILE` to check a different
manifest. The command exits 0 if every pull has an open row and 1 if any
pull lacks one. It exits 2 if the manifest is unreadable, exceeds 16 MiB,
is not valid JSON, lacks a `contributions` list or contains a row without
an integer `number` or a string `state`.

Each contribution record in `upstream-contributions.json` may also carry two
optional lists that do not change the README table:
`fixes_issues` (sorted positive upstream issue numbers named after `Fixes`,
`Closes` or `Refs` in the pull body) and `related` (sorted objects with
`number`, `kind` one of `pull` or `issue`, `author`, `reason` one of
`same-files`, `same-patch-id` or `same-subject`, `state`, and `seen`
`YYYY-MM-DD` date). `fixes_issues` only grows: fill stores the union of the
stored numbers and the numbers in the pull body. Fill refreshes `related` rows
in place: a freshly found row replaces the stored row with the same number and
keeps only that row's first `seen` date, so a pull that changes from open to
merged updates its `state` (`_fill_entry` and `merge_related` in
`scripts/upstream_links_manifest.py`). Run `python3 scripts/upstream_links.py fill` (`--dry-run`
to preview without writing) to populate both fields for open and merged
manifest records from the forge. Fill and check send GET requests only, post
nothing and need no credentials. Live matching checks shared files and subjects;
same-patch-id is not checked live, and forge-supplied patch IDs are ignored.
The schema retains that reason for separately supplied evidence. Repeat `fill --pull N` to narrow a fill to named open or merged manifest rows
(`_fill_targets` in `scripts/upstream_links_manifest.py`), for example
`python3 scripts/upstream_links.py fill --dry-run --pull 24970 --pull 24973`.
Candidate pulls are scanned once per run from the later of the earliest scoped
opening and UTC midnight 14 days before the run date
(`DEFAULT_FILL_MAX_AGE_DAYS`); each pull's changed files are fetched at most
once. For every own pull opened
before this boundary, fill prints `N: candidates updated before DATE not read
(fill age limit)`. This includes old open candidates that could still overlap;
the line reports incomplete history, and the manifest makes no claim that
those candidates were checked. Widen the history with `fill --max-age-days 30`
(accepted range: 1 through 365 days). A candidate list that is too long fails
with exit 2 and writes nothing. That happens when more than 1000 pulls match
(`MAX_PULL_ROWS`), or when the last permitted page (the 100th at the default
page size, `max_pull_pages`) ends without completion evidence: no
empty page, no `Link` header with relations but no `next`, no reached
`X-Total-Count` and no update older than the window (`read_candidate_pulls` in
`scripts/upstream_links_forge.py`, `_listing_complete` in
`scripts/upstream_links_parse.py`); shorten the window to retry. Run
`python3 scripts/upstream_links.py check` (each `check --pull N` adds targets via
`_check_targets` in `scripts/upstream_links.py` for any open pull not yet in
the manifest) to list newly discovered potential overlaps.
It exits 1 when at least one unrecorded related pull by another author is open
or merged after the own pull was opened. With `--warn-file PATH` it writes the
findings to the new file `PATH` and exits 0 instead; an existing `PATH` is an
error (exit 2).

The daily `upstream.yml` workflow runs this check alongside `upstream_drift.py`,
with a window of the last 7 days. New overlaps and undecided comparisons leave
the job green: a warning annotation counts the report lines, and the job summary and
the `upstream-overlaps` artifact list them. No patch needs to be applied; record
your own pull `N` with `fill --pull N` to keep its relations. A read error or a
crash of the scan turns the job red.

The daily scan never looks back further than those 7 days. If the job was red for
more than 7 days, or your own pull request now touches other files, run `check`
by hand with an earlier `--since` date.

The overlap job first checks that each of your open pull requests has a manifest
row in state `open`. This step sets only `FFMPEG_FORGEJO_LOGIN` and uses the same
default host and repository as the scan. If it fails or exceeds five minutes, the
overlap scan still runs and the job is red.

By default, `check` scans updates since the manifest's `checked` date minus
7 days. Use `check --since YYYY-MM-DD` to override that window for a catch-up
run. Recorded related rows do not trigger
candidate file reads. A candidate recorded for one own pull can still need
files for another. Same-author candidates, closed unmerged candidates and
candidates merged at or before the own pull opened are skipped before file
reads; candidates updated before an own pull opened are also skipped. Older
open candidates remain eligible when their updates fall inside the run window
and at or after that own opening. Every remaining candidate can
match files even when its subject differs. Existing related
records are retained; skipped candidates produce no new records.
When a candidate's file listing is incomplete at the 1500-name or 30-page
limit without a proven shared file, `fill --dry-run`, `fill` and `check` print
its pull number, the number of files read and `same-files undecided`; it is
not recorded as a relation, and `check` exits 1 for the undecided comparison
(0 with `--warn-file`).
A proven shared file in a partial prefix remains a relation, with an explicit
incomplete-files diagnostic. Same-files matching remains a broad signal.
The candidate list is sorted by update time, and an update moves a pull to page
1. After a list of two or more pages the scan therefore reads page 1 again, so
a pull that was updated before its page was read is not missed
(`read_candidate_pulls`). This closing read ends at the page that holds the
first row of the previous read or an older update, and the last reading of a
pull counts. If it needs more than one page, it is repeated. A list that still
changes after three closing reads, or 50 or more updates at once at the default
page size, stops the scan with exit 2. Two rare cases stay open until the next
run: a pull deleted during the scan moves the rows behind it up, and a pull
updated in the same second as the first row may be listed behind it.
File and candidate pagination stops on an empty page, a server `Link` header
with relations but no next relation, or a reached `X-Total-Count`. Each Link
entry's `rel` parameter is read independently of parameter order, case and
quoting, with space-separated relation values. Only the exact `next` relation
continues; unknown relations still prove completion. An entry without `rel`
supplies no relation evidence. A short nonempty page alone never proves
completion; the next page is read within the 30-page budget.
At exactly the name cap, an available extra page is read without retaining more
names: empty proves completion and more names prove overflow. If all file pages
are used without completion evidence, external candidates remain undecided and
own pull listings fail with exit 2.

Each run pauses 0.5 seconds before every request, including the first, and
retains the 30-second timeout of each blocking network operation
(`REQUEST_TIMEOUT`). The pull list is the slow request: it is read in pages of
10 (`FFMPEG_FORGEJO_PULL_PAGE`, 1 to 50) with a 60-second limit
(`PULL_LIST_TIMEOUT`), and a page lost to a network failure, a cut-off body or an
HTTP error status is tried once more after 10 seconds. If it stays unread, or
70.5 seconds of the scan budget are not left for the second try, the command
names the page and exits 2.
File listings keep pages of 50. A first fill costs `N + P + F`
requests for `N` own pulls, `P` list pages and `F` total fetched file pages
across distinct own and eligible candidate pulls (with one file page per
pull, the measured two-pull window of 556 candidates needs 56 list pages and
one closing read, at most 564 requests and 282 seconds of pauses plus network
time, before author and memo savings). Each list page that is read a second
time adds one request and 10.5 seconds of pauses to these numbers.
`RequestBudget.__call__` in `scripts/upstream_links_forge.py` admits a request
only while more than `REQUEST_TIMEOUT` plus the 0.5-second pause (30.5 seconds)
of the scan budget remains; a list page needs 60.5 seconds. Before request 564
the scan has paused 563 times (281.5 seconds), so 1848 seconds remain (2160
minus the 30.5-second reserve minus 281.5) for the network and local work of the
563 earlier requests, about 3.3 seconds each. At 25 ms per request, all 564
requests are admitted, and the
window still exits 2 when the earlier requests average more than about 3.3
seconds; narrow a fill with
`fill --pull N` (`_fill_targets` in `scripts/upstream_links_manifest.py`), or
narrow a check's candidate window with `check --since YYYY-MM-DD`
(`check_window` in `scripts/upstream_links.py`), or add check targets with
`check --pull N` (`_check_targets` in `scripts/upstream_links.py`).
Both commands derive their request cap as
`N + 230 + (N + 1000) * 30` at the default page size: the own-pull count, 100
list pages and 15 closing pages with one retry each, 1000 candidate rows and 30
file pages per pull. Both page counts follow the page size, so the list always
holds 1000 rows. Before reading files, a progress
line gives the candidate count, expected requests assuming one file page per
pull and a file-page upper bound.
The monotonic `SCAN_BUDGET_SECONDS` budget is 2160 seconds for network waits
in either command; detected exhaustion prints `incomplete scan` and exits 2
before publishing.

That 2160-second budget (2129.5 usable seconds after the 30.5-second reserve)
is sized from the 1000-candidate cap: for `N` open targets in
`upstream-contributions.json`, a cap-sized scan makes `N + 101`
pre-plan requests at the default page size when no page is lost and the list
needs one closing request, and at most `N + 1000` single-page file listings. At the pace
measured in one scheduled `upstream.yml` run on 2026-11-24 (about 3.6 seconds
per pre-plan request and 1.08 seconds per file listing, 0.5-second pacing
included; its list pages held 50 rows), the 23 open targets of that run need
1551.24 seconds, or 1861.49 seconds with a 1.2 headroom factor.
`test_scan_budget_covers_candidate_cap_at_measured_ci_pace` in
`tests/test_workflow_actions.py` pins this bound and turns red at 71 open
targets. Lost pages, further closing reads and a smaller
`FFMPEG_FORGEJO_PULL_PAGE` use the headroom; page size 1 needs up to 1000 list
requests. A scan that runs out of time prints `incomplete scan` and exits 2; it
never returns a shorter list.

Admission reserves pacing and a full network-operation
timeout, and elapsed time is checked again after pacing and each fetch.
A single read-only daemon worker performs
each fetch; waiting ends at the remaining scan budget even if the socket keeps
making progress. Fill checks the same deadline during preparation and
immediately before atomic replacement; detected expiry refuses publication with
exit 2 and attempts staging-file and lock cleanup with the error reporting
described below.
Local CPU work and local file operations are not interrupted, so the budget is
not a hard whole-run time limit. On detected expiry no further fetch is
admitted; the process can exit while the outstanding read finishes. Overlaps run
in a separate workflow job, independent of drift, with a timeout of that
budget plus 35 minutes (71 minutes); a workflow test pins this relationship.
The maximum 4096 own pulls admit 157206 requests:
78603 seconds of pacing, or 4801683 seconds including one blocking operation
of 30 seconds per request (60 per list page), so the request cap alone cannot bound job time.
A request above the cap exits 2 with its
count, cap, window start, candidate count and narrowing option. A failure
before publication leaves the manifest unchanged and reports the original error
together with every failed staging-file or lock cleanup path (exit 2). After
replacement, cleanup failure exits 3 with
`published ...; cleanup incomplete; exit 3` and one `leftover:` line per failed
cleanup path; the published manifest stays in place.
Status 3 is reserved for completed manifest or `--fix` writes with leftover
cleanup files; clean fills and repairs
exit 0.
Check exits 0 without overlaps, 1 for overlaps or undecided file comparisons
(0 with `--warn-file`),
and both commands exit 2 for read, input or incomplete-scan errors. Check never
writes the manifest, only the `--warn-file` path, and cannot reach status 3. Treat status 3 as a visible failure requiring
cleanup review before another writing fill or `--fix` repair; do not roll back
the published bytes.
Fill keeps its sibling temporary file private until content is written and
synced, then copies only the manifest's user/group/other read, write and execute
bits before atomic replacement. Set-id and sticky bits are not copied; a mode
change failure aborts before publication with exit 2.
Age and incomplete-file notices print independently of record changes on both
dry-run and writing paths. When records are unchanged, fill preserves the exact
manifest bytes and takes no lock. Fill refuses content changed since the initial
read; writing fills and `upstream_drift.py --fix` share an exclusive sibling
lock. A leftover lock blocks writing fills and `--fix` repairs with its path
(relative to the working directory when
`--root` is relative) and a stale-lock rule: confirm no fill and no `--fix`
repair is running for that
manifest, then review and
remove the lock before retrying. No automatic lock
removal occurs. Other writers must coordinate
with that lock to exclude edits during the final compare-and-replace step.
Missing or malformed decision fields, responses over 16 MiB, titles or paths
over 4096 characters, names over 256 characters, own pull bodies over 256 Ki characters,
inline file lists over 3000 names, duplicate JSON keys, and JSON objects over
1024 keys fail with exit 2. Related authors use the shared
`MAX_RELATED_AUTHOR_CHARS` limit of 256; only nonblank printable text is
accepted, excluding every control character and line separator before
diagnostics. Issue parsing permits
at most 64 clauses and 1024 references, including repeats; excess is an error.
The body limits apply to own pulls only: the body of a listed pull is never
parsed, and only its type is checked.
Each closing clause starts a comma-, `and`- or `or`-separated item list.
Only whole `#N` items and exact configured repository issue URLs are local.
Repository-prefixed hashes (including the configured repository) and foreign
issue URLs are ignored and counted in one line per pull. Prose, unhashed
numbers, versions and hashes glued to words end the list.
Shorten a fill with `fill --max-age-days N` (`fill_window` in
`scripts/upstream_links_manifest.py`), select rows with `fill --pull N`
(`_fill_targets` in `scripts/upstream_links_manifest.py`), narrow a check's
candidate window with `check --since YYYY-MM-DD` (`check_window` in
`scripts/upstream_links.py`), or add check targets with `check --pull N`
(`_check_targets` in `scripts/upstream_links.py`). The week-long margin revisits
recent updates
around the drift snapshot, which can advance independently of the link scan;
fill preserves that snapshot date. The fill age limit does not apply to check;
its effective window remains the later of the earliest scoped opening and
the checked date minus 7 days (or `--since`). Related `seen` dates record
proven links, not coverage of unread history.
