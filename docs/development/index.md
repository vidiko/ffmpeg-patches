# Contribute

[CONTRIBUTING.md](https://github.com/vidiko/ffmpeg-patches/blob/main/CONTRIBUTING.md) holds the development workflow, the coding standards and the local checks.

## Common tasks

- [Change a patch](../guides/change-a-patch.md): edit a commit and export the series again.
- [Prepare a pull request for FFmpeg](../guides/submit-upstream.md): look for the same bug elsewhere before you send a fix.
- [Checks](../reference/checks.md): what runs on a pull request, and how to run it yourself.

## Background

- [Decisions](../adr/README.md) records why the series is built the way it is.
- [hqdn3d on the GPU](../measurements/hqdn3d-gpu.md) holds the speed and quality measurements of the GPU denoiser.

## Workflow runs

| Workflow | What it covers |
| :--- | :--- |
| [Series](https://github.com/vidiko/ffmpeg-patches/actions/workflows/series.yml) | Series check, unit tests, FFmpeg build and tests |
| [Consumer stacks](https://github.com/vidiko/ffmpeg-patches/actions/workflows/consumers.yml) | The patches of VMAFx and Pelorus on top of the series |
| [FFmpeg master](https://github.com/vidiko/ffmpeg-patches/actions/workflows/master.yml) | The series on the newest FFmpeg sources, every night |
| [Upstream drift](https://github.com/vidiko/ffmpeg-patches/actions/workflows/upstream.yml) | Recorded pull request states against the FFmpeg forge |
| [Upstream conflicts](https://github.com/vidiko/ffmpeg-patches/actions/workflows/upstream-conflicts.yml) | Open FFmpeg pull requests that no longer merge |
| [Release](https://github.com/vidiko/ffmpeg-patches/actions/workflows/release.yml) | Gate, build and signatures of a release |
| [Scanners](https://github.com/vidiko/ffmpeg-patches/actions/workflows/scanners.yml) | Secrets, dependencies, code and workflow scans |
| [Docs](https://github.com/vidiko/ffmpeg-patches/actions/workflows/docs.yml) | Build, links and publication of this site |
| [REUSE](https://github.com/vidiko/ffmpeg-patches/actions/workflows/reuse.yml) | Licence information of every file |
