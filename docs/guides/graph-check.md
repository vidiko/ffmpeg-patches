# Graph check

When two linked filters share no pixel or sample format, libavfilter inserts
a converter named `auto_<filter>_<n>` without asking. On a hardware path
(for example the Vulkan and CUDA import of 0007) that converter is a silent
software round trip. FFmpeg 8.0 and later dump the negotiated graph, and
`scripts/graph_check.py` exits 1 when the dump contains such a converter:

```sh
ffmpeg <inputs> <filters> <outputs> \
    -print_graphs_file graphs.json -print_graphs_format json
python3 scripts/graph_check.py graphs.json            # 1 on auto_scale_0 ...
python3 scripts/graph_check.py graphs.json --allow aresample
```

`tests/test_graph_check.py` runs it on two real dumps, one with an
`auto_scale_0` and one without.
