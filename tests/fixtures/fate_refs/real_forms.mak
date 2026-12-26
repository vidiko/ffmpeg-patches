# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2000-2026 the FFmpeg developers
# FFmpeg tests/fate/ffmpeg.mak and libswresample.mak at e482e5b42091e2390b3756291217e6465c3895bf.
fate-ffmpeg-error-rate-fail: CMD = ffmpeg -i $(TARGET_SAMPLES)/mkv/h264_tta_undecodable.mkv -c:v copy -f null -; test $$? -eq 69
fate-ffmpeg-error-rate-pass: CMD = ffmpeg -i $(TARGET_SAMPLES)/mkv/h264_tta_undecodable.mkv -c:v copy -f null - -max_error_rate 1
fate-swr-resample-realloc: CMD = run libswresample/tests/swresample_resample_realloc$(EXESUF)
