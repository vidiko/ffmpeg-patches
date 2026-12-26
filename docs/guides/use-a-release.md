# Use a release

A release is a fixed state of the series with checksums and signatures. Pin its tag and the SHA-256 of its archive in your build.

## Download, check and apply

You need the GitHub command line tool `gh` and [cosign](https://docs.sigstore.dev/cosign/). Set `version` to a tag from the [release page](https://github.com/vidiko/ffmpeg-patches/releases):

```bash
version=v0.0.0
owner=vidiko
```

`owner` is the GitHub organisation that signed the release. The repository moved to `vidiko` after `v0.7.0`, and a signature keeps the name it was made under, so use `owner=VMAFx` for `v0.7.0` and older.

Then run this as one command. It stops at the first step that fails, so nothing from an archive that fails a check is unpacked or run:

```bash
gh release download "$version" --repo vidiko/ffmpeg-patches &&
cosign verify-blob --bundle SHA256SUMS.sigstore.json \
  --certificate-identity "https://github.com/$owner/ffmpeg-patches/.github/workflows/release-build.yml@refs/tags/$version" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com SHA256SUMS &&
sha256sum --check SHA256SUMS &&
gh attestation verify "ffmpeg-patches-$version.tar.gz" --repo "$owner/ffmpeg-patches" \
  --bundle "ffmpeg-patches-$version.provenance.sigstore.json" &&
tar -xzf "ffmpeg-patches-$version.tar.gz" &&
cd "ffmpeg-patches-$version" &&
. ./base.env &&
git clone --branch "$FFMPEG_TAG" --depth 1 "$FFMPEG_REMOTE" ffmpeg &&
python3 scripts/series.py apply --expect-base ffmpeg
```

You can also apply the patches without the script: run `git am --3way` on each file in the order of `series.txt`.

The archives of `v0.7.0`, `v0.8.0-rc.1` and `v0.8.0-rc.2` lack modules that `scripts/series.py` imports, so the script stops there with `ModuleNotFoundError`. For those releases use `git am`, or clone the repository at the tag.

## Files of a release

| File | Content |
| :--- | :--- |
| `ffmpeg-patches-<tag>.tar.gz` | The series as committed, with `scripts/series.py` and, except in the three releases named above, the modules it imports. The same commit always gives the same bytes. |
| `ffmpeg-patches-<tag>.spdx.json` | SPDX bill of materials of the archive |
| `ffmpeg-patches-<tag>.provenance.sigstore.json` | SLSA build provenance, signed by the build workflow |
| `SHA256SUMS`, `SHA256SUMS.sigstore.json` | Checksums and their cosign signature |

## How a release is made

A tag `vX.Y.Z` publishes a release, and `vX.Y.Z-rc.N` a prerelease. [`release.yml`](https://github.com/vidiko/ffmpeg-patches/blob/main/.github/workflows/release.yml) first runs the full gate on the tagged commit. [`release-build.yml`](https://github.com/vidiko/ffmpeg-patches/blob/main/.github/workflows/release-build.yml) then builds and signs the files.

The release notes list the FFmpeg base and every patch with its upstream state. [Status and roadmap](../status.md#version-numbers) explains the version numbers.
