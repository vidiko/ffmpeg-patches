# Get started

This page patches an FFmpeg checkout with the series. The repository ships patches only, so building FFmpeg stays your own step.

You need `git`, bash or zsh and Python 3.11 or newer. Applying the series needs no Python package.

## Apply the series

```bash
git clone https://github.com/vidiko/ffmpeg-patches
cd ffmpeg-patches
. ./base.env
git clone --branch "$FFMPEG_TAG" --depth 1 "$FFMPEG_REMOTE" ffmpeg
test "$(git -C ffmpeg rev-parse HEAD)" = "$FFMPEG_COMMIT"
python3 scripts/series.py apply --expect-base ffmpeg
```

[`base.env`](https://github.com/vidiko/ffmpeg-patches/blob/main/base.env) names the FFmpeg release and the commit its tag must point to. The `test` line fails when the tag points somewhere else, and `--expect-base` refuses any other starting commit.

The checkout in `ffmpeg` now holds one commit per patch. Configure and build it as you would build FFmpeg.

## Read the result

`apply` prints one line per patch. The word tells you what happened:

| Result | Meaning |
| :--- | :--- |
| `applied` | The patch is in the tree. |
| `conflict` | The patch did not apply. The run stops there, unless you gave `--keep-going`. |
| `upstream` | The patch failed to apply, but its added lines appear in the target files. Check their order and behavior before dropping the patch. On the pinned release this is an error. |
| `not-tried` | An earlier patch conflicted, so this one was not attempted. |

Your own git configuration does not affect the run.

## Next steps

- [Use a release](guides/use-a-release.md) to pin a signed archive instead of a clone.
- [How the series works](guides/how-it-works.md) follows a fix until it leaves the series.
- [Patches](reference/patches.md) lists what each patch changes.
