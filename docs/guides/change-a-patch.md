# Change a patch

1. Apply the series onto the pinned release: [Get started](../start.md).
2. Commit, amend or reorder in that checkout. Keep FFmpeg's commit message
   style and add a `Signed-off-by` trailer.
3. Regenerate: `python3 scripts/series.py export ffmpeg`. Metadata follows
   its patch when the number changes.
4. Write or update `patches/NNNN-slug.toml` and run `make test`, then
   `make lengths FFMPEG_TREE=ffmpeg` to catch a function grown past the
   60-line cap (HISS-04) before it reaches CI.
5. If a patch name or number changes, rename any old `.toml` sidecar that
   export left behind after a slug change to match. Update matching paths
   and comments in `REUSE.toml`, if present, and any existing record in
   `upstream-contributions.json`. Update current-series references in
   sidecar text, `README.md`, `docs/`, `tests/` (including numbered patch
   lookups), and `.github/workflows/`; preserve historical references and
   synthetic fixture names. Regenerate the table with
   `python3 scripts/series.py contributions --write`, then run
   `python3 scripts/series.py check`. It reports sidecar, contribution
   record and libplacebo credit mismatches; review other REUSE paths and
   references by hand.
   Add a record when submitting a patch upstream; keep existing records in
   sync when its `status` or `upstream` link changes, then regenerate the
   table.
