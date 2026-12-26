# Status and roadmap

The series is in use before version 1.0. VMAFx and Pelorus are its two consumers, and a check applies their own patch stacks on top of the series for every pull request.

<!-- series:base -->

## Patches by state

<!-- series:counts -->

The site build counts these from the metadata files, so the numbers match the commit the site was built from. [Patches](reference/patches.md) lists them one by one.

## Known gaps

- **NVIDIA:** `hqdn3d_cuda` needs an NVIDIA card, and the hosted test machines have none. Its comparison with the CPU filter runs only where a card is present.
- **Apple:** the Metal filters are built and checked for warnings on macOS. Their output is not yet compared with the CPU filters.
- **Vulkan and OpenCL:** the hosted checks compare these filters on software devices. That does not show the speed or the driver faults of a real card.

[GPU parity in CI](reference/checks.md#gpu-parity-in-ci) names the tests.

## What comes next

Open work is planned in [milestones](https://github.com/vidiko/ffmpeg-patches/milestones). The next larger step is version 1.0, once both projects take the series from a release.

## Version numbers

Versions follow [Semantic Versioning](https://semver.org/):

- **`v0.MINOR.PATCH`** while VMAFx and Pelorus adopt the series. MINOR moves when the FFmpeg base moves or a patch is added or dropped. PATCH moves for metadata or tooling.
- **`v1.0.0`** once both consume it. From then on MAJOR moves with the FFmpeg base, because consumers then rebase their own patches. MINOR moves when a patch is added or dropped, PATCH for metadata or tooling.

[Use a release](guides/use-a-release.md) shows the files of a release and how to check them.
