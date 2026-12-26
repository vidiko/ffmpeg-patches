# How the series works

The series is a list of FFmpeg fixes in `git format-patch` form. They are applied in the order of [`series.txt`](https://github.com/vidiko/ffmpeg-patches/blob/main/series.txt) onto one pinned FFmpeg release.

<!-- series:base -->

## From finding to dropping

1. **Found.** A project hits an FFmpeg bug, or work on the series finds one.
2. **Added.** The fix becomes a patch for the pinned release, with a metadata file beside it.
3. **Sent.** The fix goes to FFmpeg as a pull request where that applies.
4. **Used.** [vidiko/vmafx](https://github.com/vidiko/vmafx) and [vidiko/pelorus](https://github.com/vidiko/pelorus) apply the series first, then their own feature patches.
5. **Dropped.** Once FFmpeg has merged the fix and a release with it is pinned here, the patch leaves the series.

A fix that FFmpeg declined, or that was withdrawn or replaced, stays only while the pinned release needs it.

## Patch states

Each patch has a `.toml` file beside it that records its state:

| State | Meaning |
| :--- | :--- |
| `unsubmitted` | Not sent to FFmpeg yet |
| `submitted` | Sent; the file links the pull request |
| `merged` | In FFmpeg's sources; the pinned release does not have it yet |
| `rejected` | Declined, withdrawn or replaced |

[Repository layout](../reference/repository.md#patch-metadata) lists every metadata key.

## Why one series

A fix carried by one project is missing from the other. A fix carried by both is maintained twice and rebased twice at every FFmpeg update. [ADR-0001](../adr/0001-shared-fix-series.md) records the decision to keep each fix once.
