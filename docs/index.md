---
title: Shared FFmpeg fixes for VMAFx and Pelorus
hide:
  - navigation
  - toc
---

<!-- markdownlint-disable MD013 MD030 MD033 MD041 -->
<!-- The front page uses inline HTML for its layout. -->

<div class="vx-hero" markdown>
<div class="vx-hero__intro" markdown>

# Shared FFmpeg fixes for VMAFx and Pelorus

ffmpeg-patches holds the FFmpeg fixes that two video projects, VMAFx and Pelorus, both need. If you build FFmpeg for either of them, apply these patches first. You can also use them for your own FFmpeg build.

[Get started](start.md){ .md-button .md-button--primary }
[See the patches](reference/patches.md){ .md-button }

</div>
<div class="vx-hero__command" markdown>

Patch an FFmpeg checkout

```bash
git clone https://github.com/vidiko/ffmpeg-patches
cd ffmpeg-patches
. ./base.env
git clone --branch "$FFMPEG_TAG" --depth 1 \
  "$FFMPEG_REMOTE" ffmpeg
python3 scripts/series.py apply --expect-base ffmpeg
```

</div>
</div>

You need `git`, Python 3.11 or newer, and bash or zsh. The last command prints one line for each patch, starting with `applied`. The folder `ffmpeg` then holds the patched source.

Both projects build on these patches today, but there is no version 1.0 yet, so the set can still change between releases.

## Start here

<div class="vx-steps" markdown>

1. **Patch FFmpeg.** Clone the pinned release and apply the series: [Get started](start.md).
2. **Pin a release.** Download a signed archive and check it: [Use a release](guides/use-a-release.md).
3. **Look up a fix.** Every patch with its state in FFmpeg: [Patches](reference/patches.md).
4. **Change a patch.** Edit the commit and export it again: [Change a patch](guides/change-a-patch.md).

</div>

## How a fix travels

<figure class="vx-flow">
<svg viewBox="0 0 760 250" role="img" aria-labelledby="flow-title flow-desc">
<title id="flow-title">How a fix travels</title>
<desc id="flow-desc">A fix found in a project enters the shared series. The projects apply the series and add their own patches. The fix is also sent to FFmpeg. Once FFmpeg releases it and that release is pinned, the patch leaves the series.</desc>
<defs><marker id="flow-tip" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path class="vx-flow__tip" d="M0 0 10 5 0 10Z"/></marker></defs>
<path class="vx-flow__line" d="M180 125H220" marker-end="url(#flow-tip)"/>
<path class="vx-flow__line" d="M392 108C425 108 415 58 450 58" marker-end="url(#flow-tip)"/>
<path class="vx-flow__line" d="M392 142C425 142 415 192 450 192" marker-end="url(#flow-tip)"/>
<path class="vx-flow__line" d="M602 192H642" marker-end="url(#flow-tip)"/>
<rect class="vx-flow__find" x="10" y="90" width="170" height="70" rx="10"/>
<text x="95" y="121">Fix found</text><text class="vx-flow__label" x="95" y="142">in one of the projects</text>
<rect class="vx-flow__series" x="222" y="90" width="170" height="70" rx="10"/>
<text x="307" y="121">Shared series</text><text class="vx-flow__label" x="307" y="142">for one FFmpeg release</text>
<rect class="vx-flow__use" x="452" y="23" width="298" height="70" rx="10"/>
<text x="601" y="54">VMAFx and Pelorus apply it</text><text class="vx-flow__label" x="601" y="75">then add their own feature patches</text>
<rect class="vx-flow__send" x="452" y="157" width="150" height="70" rx="10"/>
<text x="527" y="188">Sent to FFmpeg</text><text class="vx-flow__label" x="527" y="209">as a pull request</text>
<rect class="vx-flow__series" x="644" y="157" width="106" height="70" rx="10"/>
<text x="697" y="188">Dropped</text><text class="vx-flow__label" x="697" y="209">once released</text>
</svg>
</figure>

[How the series works](guides/how-it-works.md) explains each step.

## Where things are

<div class="grid cards vx-cards" markdown>

-   [Status and roadmap](status.md)

    How far each fix is on its way into FFmpeg, and what comes next.

-   [Upstream contributions](reference/upstream.md)

    The FFmpeg pull requests of the series and their states.

-   [Checks](reference/checks.md)

    What runs on a change, on FFmpeg master and on the consumers.

-   [Tone-map parity](guides/tone-map-parity.md)

    Compare GPU tone mapping with the reference filter.

-   [Vulkan validation runs](guides/vulkan-validation.md)

    Run a filter graph under the Vulkan validation layer.

-   [Decisions](adr/README.md)

    Why the series is built the way it is.

</div>
