# Vulkan validation runs

A 600-frame H.264 Vulkan decode with `debug=validate` peaks at 2660 open file
descriptors against the 1024 soft `RLIMIT_NOFILE` default of systemd user
units, crashing inside the validation layer
(<https://github.com/KhronosGroup/Vulkan-ValidationLayers/issues/13849>).

```sh
python3 scripts/vulkan_validate_run.py -- ffmpeg -init_hw_device vulkan=vk:0,debug=validate -hwaccel vulkan -hwaccel_device vk -i clip.mp4 -f framemd5 out.framemd5
```

The runner raises the soft limit to the hard limit before FFmpeg starts, exits
78 below 4096 descriptors (raise the hard limit with `LimitNOFILE=` in the
systemd unit or `ulimit -Hn` in the parent shell), and exits 124 on timeout.
`scripts/measure_hqdn3d.py`, the `hqdn3d` test helpers,
`scripts/tonemap_parity.py` and the `hqdn3d` fault test apply the same guard
(requiring `NOFILE_NEED` in `scripts/vulkan_validate_run.py`) on every load of
`VK_LAYER_KHRONOS_validation`: `debug=validate`, `printf` or `practices` or
`1` to `3`, `layers=VK_LAYER_KHRONOS_validation`, the layer named in
`VK_INSTANCE_LAYERS`, or a matching `VK_LOADER_LAYERS_ENABLE` glob including
`~all~`. GPU-assisted validation switched on by
`VK_KHRONOS_VALIDATION_GPUAV_ENABLE=1` reached 2660 descriptors with
`debug=printf`, so every load of the layer counts as a validation run.
