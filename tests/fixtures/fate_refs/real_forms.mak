# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2000-2026 the FFmpeg developers
# FFmpeg tests/fate/ffmpeg.mak, libswresample.mak, filter-video.mak, enc_external.mak, flac.mak and utvideo.mak at e482e5b42091e2390b3756291217e6465c3895bf.
fate-ffmpeg-error-rate-fail: CMD = ffmpeg -i $(TARGET_SAMPLES)/mkv/h264_tta_undecodable.mkv -c:v copy -f null -; test $$? -eq 69
fate-ffmpeg-error-rate-pass: CMD = ffmpeg -i $(TARGET_SAMPLES)/mkv/h264_tta_undecodable.mkv -c:v copy -f null - -max_error_rate 1
fate-swr-resample-realloc: CMD = run libswresample/tests/swresample_resample_realloc$(EXESUF)
LIBX264_FIELD_TRACE = awk "\$$5 == \"pic_struct\" || \$$5 == \"delta_pic_order_cnt_bottom\" { print \$$5 \"=\" \$$8 }" "$$errfile"
FATE_FILTER_GAINMAP_SRC = testsrc2=s=64x48:r=1:d=1,scale,format=gbrpf32,split[b][a];[b]setparams=color_trc=iec61966-2-1:color_primaries=bt709[base];[a]setparams=color_trc=smpte2084:color_primaries=bt2020[alt];[base][alt]
fate-filter-overlay_yuv420_yuva420:  FILTER = "scale,format=yuva420p[over];color=black:128x128,format=yuv420p[main];[main][over]overlay=format=yuv420"
FILTER_METADATA_COMMAND = ffprobe$(PROGSSUF)$(EXESUF) -of compact=p=0 -show_entries frame=pts:frame_tags -bitexact -f lavfi
fate-flac-16-fixed:    OPTS = -lpc_type fixed
fate-utvideoenc_rgba_left: OPTS = -pix_fmt gbrap -pred left
