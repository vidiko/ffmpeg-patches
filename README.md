<!-- markdownlint-disable MD013 MD023 MD033 MD036 MD041 -->
<!-- A centred header needs inline HTML, a banner image, indented headings and
     badge lines past 80 columns, so those five rules are off for this file.
     Same directive style as docs/adr/0000-template.md. -->
<div align="center">

  <img src="docs/assets/ffmpeg-patches-readme-banner.svg" alt="ffmpeg-patches — shared FFmpeg patch series for VMAFx and Pelorus" height="120" />

  <!-- Badge block: one group, fixed order. -->
  <!-- 1 release/version -->
  [![Release](https://img.shields.io/badge/Release-Releases-3b82f6?style=for-the-badge&labelColor=111a35)](https://github.com/vidiko/ffmpeg-patches/releases)
  <!-- 3 security/scorecard -->
  [![OpenSSF Scorecard](https://img.shields.io/badge/OpenSSF-Scorecard-06b6d4?style=for-the-badge&labelColor=111a35)](https://scorecard.dev/viewer/?uri=github.com/vidiko/ffmpeg-patches)
  [![CodeRabbit](https://img.shields.io/badge/Reviews-CodeRabbit-8b5cf6?style=for-the-badge&logo=coderabbit&logoColor=white&labelColor=111a35)](https://coderabbit.ai)
  <!-- 4 standards -->
  [![HISS-21](https://img.shields.io/badge/Standards-HISS--21-06b6d4?style=for-the-badge&logo=nasa&labelColor=111a35)](AGENTS.md)
  [![Power of 10](https://img.shields.io/badge/NASA_JPL-Power_of_10-3b82f6?style=for-the-badge&logo=nasa&labelColor=111a35)](CONTRIBUTING.md#modernized-nasa-jpl-power-of-10-rules)
  [![Conventional Commits](https://img.shields.io/badge/Commits-Conventional-8b5cf6?style=for-the-badge&logo=conventionalcommits&logoColor=white&labelColor=111a35)](CONTRIBUTING.md)
  <!-- 5 licence -->
  [![License](https://img.shields.io/badge/License-EUPL--1.2_·_LGPL--2.1--or--later-3b82f6?style=for-the-badge&labelColor=111a35)](#licence)
  <!-- 6 support -->
  [![GitHub Sponsors](https://img.shields.io/badge/Sponsor-GitHub-8b5cf6?style=for-the-badge&logo=githubsponsors&logoColor=white&labelColor=111a35)](https://github.com/sponsors/lusoris)

  **Shared FFmpeg fixes for the VMAFx and Pelorus projects**

  *Consumers [`apply`](scripts/series.py) this series first and carry only their own feature patches*

</div>

ffmpeg-patches is an ordered set of FFmpeg fixes for one pinned FFmpeg release. It is for the two projects that build on it, [VMAFx](https://github.com/vidiko/vmafx) and [Pelorus](https://github.com/vidiko/pelorus), and for anyone who wants the same fixes in their own FFmpeg build.

**[Documentation](https://vidiko.github.io/ffmpeg-patches/)** · [Get started](https://vidiko.github.io/ffmpeg-patches/start/) · [Patches](https://vidiko.github.io/ffmpeg-patches/reference/patches/) · [Status](https://vidiko.github.io/ffmpeg-patches/status/)

---

## Why this project

A fix carried by one project is missing from the other. A fix carried by both is maintained twice. Here each fix lives once, with its state in FFmpeg recorded beside it ([ADR-0001](docs/adr/0001-shared-fix-series.md)).

The name says what the repository holds: FFmpeg patches. It is pronounced "eff-eff-em-peg patches". The repository moved from the VMAFx GitHub organisation to vidiko on 2026-11-20 with its name unchanged; links to github.com/VMAFx/ffmpeg-patches redirect.

## Get started

You need `git`, a POSIX shell and Python 3.11 or newer. The repository ships patches only; building FFmpeg stays your own step.

```bash
git clone https://github.com/vidiko/ffmpeg-patches
cd ffmpeg-patches
. ./base.env
git clone --branch "$FFMPEG_TAG" --depth 1 "$FFMPEG_REMOTE" ffmpeg
test "$(git -C ffmpeg rev-parse HEAD)" = "$FFMPEG_COMMIT"
python3 scripts/series.py apply --expect-base ffmpeg
```

`apply` prints one result per patch: `applied`, `conflict`, `upstream` or `not-tried`. The [start page](docs/start.md) explains them.

To pin a signed archive instead of a clone, see [Use a release](docs/guides/use-a-release.md).

## Architecture

### How it works

```mermaid
%%{init: {'theme': 'base', 'themeVariables': {'fontSize': '15px', 'primaryColor': '#111a35', 'primaryTextColor': '#e2e8f0', 'primaryBorderColor': '#3b82f6', 'lineColor': '#64748b', 'edgeLabelBackground': '#111a35', 'tertiaryColor': '#0b1020'}}}%%
flowchart LR
    found["Fix found<br/>in one of the projects"]:::find
    series["Shared series<br/>for one FFmpeg release"]:::series
    consumers["VMAFx and Pelorus<br/>apply it, then add<br/>their own patches"]:::use
    upstream["Sent to FFmpeg<br/>as a pull request"]:::send
    drop["Dropped<br/>once released"]:::series
    found --> series
    series --> consumers
    series --> upstream
    upstream --> drop
classDef find fill:#1e1533,stroke:#8b5cf6,stroke-width:2px,color:#e2e8f0
classDef series fill:#111a35,stroke:#3b82f6,stroke-width:2px,color:#e2e8f0
classDef use fill:#0b2018,stroke:#22c55e,stroke-width:2px,color:#e2e8f0
classDef send fill:#2a1d0b,stroke:#f59e0b,stroke-width:2px,color:#e2e8f0
```

- [`series.txt`](series.txt) lists the patches in order, and [`base.env`](base.env) names the FFmpeg release they apply to.
- Each patch in [`patches/`](patches/) has a `.toml` file beside it with its state: `unsubmitted`, `submitted`, `merged` or `rejected`.
- A patch leaves the series once FFmpeg has merged the fix and a release with it is pinned here. A declined or withdrawn fix stays only while the pinned release needs it.

[How the series works](docs/guides/how-it-works.md) has the details, and [Repository layout](docs/reference/repository.md) lists the main files.

## Guides and reference

| Task | Page |
| :--- | :--- |
| Change or add a patch | [Change a patch](docs/guides/change-a-patch.md) |
| Send a fix to FFmpeg | [Prepare a pull request for FFmpeg](docs/guides/submit-upstream.md) |
| Find conversions FFmpeg inserted on its own | [Graph check](docs/guides/graph-check.md) |
| Run FFmpeg under Vulkan validation | [Vulkan validation runs](docs/guides/vulkan-validation.md) |
| Compare GPU tone mapping | [Tone-map parity](docs/guides/tone-map-parity.md) |
| See what CI checks | [Checks](docs/reference/checks.md) |
| Keep the pull request records | [Contribution records](docs/reference/contributions.md) |
| Read past decisions | [Decision records](docs/adr/README.md) |

## Contribute

[CONTRIBUTING.md](CONTRIBUTING.md) holds the development workflow, the coding standards and the local checks. [Contribute](docs/development/index.md) links the workflow runs.

## Support ffmpeg-patches

**What support funds.**
- Cloud test time on an NVIDIA device for the hqdn3d_cuda parity test, which hosted runners cannot run.
- Cloud test time on an Apple host to compare the Metal (VideoToolbox) filters with the CPU filters.

Sponsor on [GitHub Sponsors](https://github.com/sponsors/lusoris), any amount; no support or priority is sold. Open Collective: pending.

## Roadmap and releases

The series is in use before version 1.0. A check applies the patch stacks of both projects on top of it for every pull request.

Not covered yet: `hqdn3d_cuda` is compared with the CPU filter only where an NVIDIA card is present, and the output of the Metal filters is not compared at all. [Status and roadmap](docs/status.md) has the patch counts, the plan and the version rules.

[Releases](https://github.com/vidiko/ffmpeg-patches/releases) carry a signed archive, a bill of materials and build provenance.

## Upstream and licence

### Upstream contributions

Pull requests on the FFmpeg forge that came out of this series and its consumers, and those of other authors that the series backports. A row without a series patch is a change the series does not carry.

<details>
<summary>Show the table</summary>

<!-- upstream-contributions:start -->
| Pull request | Target | State | Change | Series patch |
| --- | --- | --- | --- | --- |
| [24045](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/24045) | `master` | merged 2026-08-07 (`63d0237033cc`), in n9.1 | avutil/hwcontext_vulkan: Query export support with the real image flags | none |
| [24835](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/24835) | `master` | merged 2026-10-19 (`fd9a8f25a07b`), in n9.1 | avfilter/vf_tonemap_opencl: zero the peak detection buffer | none |
| [24970](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/24970) | `master` | merged 2026-12-05 (`b4379bc26349`), in no release yet | avutil/vulkan: don't release frames to VK_QUEUE_FAMILY_IGNORED | 0001 |
| [24973](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/24973) | `master` | open | avfilter/vf_libvmaf: fix error paths (frame leak, frame count, uninitialized score, CUDA context) | 0041 |
| [24974](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/24974) | `master` | merged 2026-10-20 (`2a8c6d30b934`), in n9.1 | avcodec/av1dec: remove the coding bias from exported chroma grain params | none |
| [24975](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/24975) | `release/9.0` | merged 2026-10-12 (`7e93014c5bbb`), in n9.0.3 | [release/9.0] hwcontext_vulkan: only originate host image layout transitions from copyable layouts | none |
| [24977](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/24977) | `master` | open | avcodec/vaapi_encode_h265: enable cu_qp_delta for ROI in CQP mode | none |
| [24978](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/24978) | `master` | open | avfilter/vf_libvmaf: add max pool method, reject unknown ones | none |
| [24993](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/24993) | `master` | closed | avcodec/nvenc: keep hevc_nvenc user data SEI within the picture limit | none |
| [24994](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/24994) | `master` | merged 2026-10-24 (`96b7f8281a5f`), in no release yet | avcodec/nvenc: drop hevc_nvenc SEI above a fixed size | 0003 |
| [25053](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25053) | `master` | open | hwcontext_vulkan: import a frame again when the CUDA context changes | 0007 |
| [25060](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25060) | `release/9.0` | merged 2026-10-14 (`669f5ab083c7`), in n9.0.3 | [release/9.0] vulkan: de-phase queue rotation and pin video pools to a single queue | none |
| [25109](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25109) | `master` | open | avutil/hwcontext_vaapi: accept GR1616 for P010/P012 DRM import | 0004 |
| [25110](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25110) | `master` | closed | avutil/hwcontext_vulkan: wait on the CPU before RADV DRM mapping | 0006 |
| [25111](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25111) | `master` | closed | Fix GCC 14 and 16 warnings in libavcodec, libavfilter, libavformat and tests | 0002 |
| [25112](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25112) | `master` | merged 2026-10-16 (`30b16e57ff3d`), in n9.1 | ffbuild/library.mak: add the devprogs target | none |
| [25189](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25189) | `master` | merged 2026-10-18 (`ffb15c94c286`), in n9.1 | avfilter/Makefile: link cuda/load_helper.o into three CUDA filters | none |
| [25468](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25468) | `master` | merged 2026-10-27 (`fa4daf630eb5`), in no release yet | avcodec/rv60dec: validate angular prediction buffer bounds | none |
| [25469](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25469) | `master` | open | swresample/tests/swresample: allocate sample buffers and test indices | none |
| [25470](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25470) | `master` | open | avcodec/tests: give large test buffers static storage | none |
| [25471](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25471) | `master` | open | tools/ismindex: allocate output paths and report manifest errors | none |
| [25473](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25473) | `master` | open | avfilter/vf_find_rect: assert the mipmap search pass bounds | none |
| [25474](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25474) | `master` | merged 2026-11-15 (`afa6f9089798`), in no release yet | avfilter: fix GCC 14 and 16 warnings in vf_median, af_firequalizer and af_afftfilt | none |
| [25475](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25475) | `master` | open | avformat: fix GCC 14 and 16 -Wformat-truncation warnings in dashenc, matroskaenc and smoothstreamingenc | none |
| [25476](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25476) | `master` | open | avformat: fix GCC 14 and 16 warnings in nspdec and rtsp | none |
| [25477](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25477) | `master` | closed | avcodec/ffv1enc: move float remap scratch off the stack | none |
| [25478](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25478) | `master` | merged 2026-11-12 (`25cc947f444f`), in no release yet | avcodec/aac: fix GCC 14 and 16 -Wstringop-overflow warnings in aacenc and aacsbr | none |
| [25479](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25479) | `master` | open | avcodec: fix GCC 14 and 16 warnings in a64multienc, h264dec, vlc and wmadec | none |
| [25480](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25480) | `master` | open | tests/checkasm/vvc: fix GCC 14 and 16 -Wstack-usage warnings | none |
| [25481](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25481) | `master` | open | tests/checkasm: move large scratch buffers to the heap | none |
| [25483](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25483) | `master` | merged 2026-11-02 (`f675c507e20a`), in no release yet | avcodec/adpcm: fix GCC 14 and 16 unused warnings in single-decoder builds | none |
| [25533](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25533) | `master` | open | checkasm/snowdsp: Include intmath before public headers | 0035 |
| [25534](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25534) | `master` | open | avcodec/aom_film_grain: Assume the predicted luma point bound | 0036 |
| [25535](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25535) | `master` | merged 2026-11-07 (`0706d0ab1fad`), in no release yet | avcodec/vvc/intra_template: bound reference corner extension | 0037 |
| [25536](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25536) | `master` | open | avcodec/wmalosslessdec: Clear subframe flags as an array | 0038 |
| [25611](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25611) | `master` | open | tools/ismindex: check option values and report index write errors | none |
| [25612](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25612) | `master` | open | avfilter/vf_find_rect: fix allocation and coarse search error paths | none |
| [25613](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25613) | `master` | open | avfilter/vf_libvmaf: reject unknown log formats | none |
| [25614](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25614) | `master` | open | avcodec/qsvdec: remove the bias from exported AV1 film grain chroma params | none |
| [25618](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25618) | `master` | open | avformat/rtsp: check command errors and reject truncated requests | none |
| [25619](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25619) | `master` | open | avformat/dashenc: propagate playlist and close errors | none |
| [25620](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25620) | `master` | open | avformat/smoothstreamingenc: propagate fragment header errors | none |
| [25631](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25631) | `master` | open | avfilter/vf_normalize: fix white and black point scaling | none |
| [25664](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25664) | `master` | open | avcodec/aom_film_grain: Derive predicted points without residual | none |
| [25707](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25707) | `master` | merged 2026-12-18 (`0626785fdd1a`), in no release yet | avcodec/vulkan: keep the queue family owner in video barriers | none |
| [25708](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25708) | `master` | open | avfilter/vf_libvmaf: accept more planar CUDA formats and copy all planes | 0039, 0040 |
| [25710](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25710) | `master` | open | avcodec/qsvdec: export the film grain chroma subsampling | none |
| [25712](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25712) | `master` | open | avfilter/vf_libvmaf: report a failed log write | none |
| [25713](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25713) | `master` | open | avformat/tests: add an RTSP command serialization test | none |
| [25714](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25714) | `master` | open | avformat/rtsp: invalidate the control connection after a failed write | none |
| [25719](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25719) | `master` | open | avcodec/aom_film_grain: Fix two AFGS1 field misalignments | none |
| [25724](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25724) | `master` | open | fate/filter-video: add find_rect tests | none |
| [25725](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25725) | `master` | open | avfilter/vf_find_rect: replicate the right edge when downscaling | none |
| [25726](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25726) | `master` | open | avformat/rtsp: check three unchecked control-connection writes | none |
| [25735](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25735) | `master` | open | avformat/dashenc: do not evict old segments after a failed segment | none |
| [25736](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25736) | `master` | open | avfilter/vf_normalize: refresh points after runtime commands | none |
| [25749](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25749) | `master` | open | avformat/dashenc: do not delete output dir in single-file trimming | none |
| [25760](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25760) | `master` | open | avformat/rtspdec: use invalid data for unmapped PLAY and PAUSE replies | none |
| [25761](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25761) | `master` | open | avformat/rtsp: keep the original error in three error paths | none |
| [25765](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25765) | `master` | open | avformat/dashenc: evict segments only after the manifest is written | none |
| [25802](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25802) | `master` | open | avformat/rtspenc: return EPIPE instead of EOF when the TCP connection breaks | none |
| [25867](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25867) | `master` | open | avfilter/vf_zscale: keep the light levels when linearising | 0013 |
| [25875](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25875) | `master` | merged 2026-11-24 (`e5b51e8b609e`), in no release yet | avcodec: add a qpfile option to libaom-av1, libsvtav1 and libx264 | 0042 |
| [25879](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25879) | `master` | open | avfilter/vf_hqdn3d_vulkan: add a Vulkan hqdn3d filter | 0023 |
| [25885](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25885) | `master` | open | avfilter/vf_tonemap: add the bt2408_hable tone map | 0011, 0012 |
| [25893](https://code.ffmpeg.org/FFmpeg/FFmpeg/pulls/25893) | `master` | open | avfilter/vf_hqdn3d: clamp the lowpass result to 16 bits | none |

State read from the FFmpeg forge on 2026-12-23.
<!-- upstream-contributions:end -->

</details>

[Upstream contributions](docs/reference/upstream.md) shows the same table on the site.

### Licence

The patches change FFmpeg's sources and keep the licence of the files they
change: LGPL-2.1-or-later, and GPL-2.0-or-later for the `hqdn3d` filters. The
tooling and documentation are EUPL-1.2. `REUSE.toml` records every file.

## Standards & Governance

<!-- praetor:readme-governance:start -->
Praetor manages this repository's declared governance policy. This managed
block records adoption state; it is not a verification certificate.

**Verification**: `make verify-all` runs the repository's configured
verification cascade.

**HISS Audit**: `praetorctl audit` enforces policy, generated-surface
integrity, and the debt ratchet.

**Context Sync**: `praetorctl compile-context --verify` verifies every
generated agent context against `AGENTS.md`.

**Debt Baseline**: `.standards-baseline.json` anchors the debt ratchet at
1 recorded infraction; audit forbids growth.
<!-- praetor:readme-governance:end -->
