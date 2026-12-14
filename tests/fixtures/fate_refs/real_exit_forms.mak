# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2000-2026 the FFmpeg developers
# From tests/fate/astc.mak, ffmpeg.mak, jpegapp.mak and mov.mak at e482e5b42091e2390b3756291217e6465c3895bf (continuations joined).
fate-astc-ktx-hdr-reject: CMD =  ffmpeg -y -f lavfi -i "testsrc=size=128x128,format=gbrapf32" -threads 1 -c:v libastcenc -block_size 8x8 -frames:v 1 -f ktx - ; test $$? -ne 0
fate-mpeg2-seq-end-skip-threshold: SKIP_OPT = skip_threshold
fate-mpeg2-seq-end-skip-factor: SKIP_OPT = skip_factor
fate-ffmpeg-speedhq-qp-rd: CMD = ffmpeg -f lavfi -i testsrc2=s=32x32,format=yuv444p -frames:v 1 -c:v speedhq -q:v 12 -mbd rd -mpv_flags +qp_rd -f null -; test $$? -ne 0
fate-ffmpeg-speedhq-masking: CMD = ffmpeg -f lavfi -i testsrc2=s=128x128,format=yuv444p -frames:v 1 -c:v speedhq -b:v 100k -lumi_mask 5 -f null -; test $$? -ne 0
fate-ffmpeg-error-rate-fail: CMD = ffmpeg -i $(TARGET_SAMPLES)/mkv/h264_tta_undecodable.mkv -c:v copy -f null -; test $$? -eq 69
fate-ffmpeg-negative-t: CMD = ffmpeg                                                                -stream_loop -1 -f rawvideo -s 352x288 -pix_fmt yuv420p -i $(TARGET_PATH)/tests/data/vsynth1.yuv -c copy -f null -t -1 -; test $$? -ne 0
fate-ffmpeg-negative-input-t: CMD = ffmpeg                                                         -stream_loop -1 -f rawvideo -s 352x288 -pix_fmt yuv420p -t -1 -i $(TARGET_PATH)/tests/data/vsynth1.yuv -c copy -f null -; test $$? -ne 0
fate-mpeg2-seq-end-skip-threshold fate-mpeg2-seq-end-skip-factor: CMD = ffmpeg -filter_complex color=s=64x64:r=25:d=0.08 -c:v mpeg2video -$(SKIP_OPT) 1 -seq_end 1 -f mpeg2video -; test $$? -ne 0
fate-bsf-jpegapp-missing: CMD =  ffmpeg -xerror -i $(TARGET_SAMPLES)/smjpeg/scenwin.mjpg -map 0:v:0 -frames:v 3 -c:v copy -bsf:v "jpegapp=sidecar=00000000" -fflags +bitexact -f null -; test $$? -ne 0
fate-bsf-jpegapp-oversize: CMD =  ffmpeg -xerror -i $(TARGET_SAMPLES)/smjpeg/scenwin.mjpg -map 0:v:0 -frames:v 3 -c:v copy -bsf:v "jpegapp=sidecar=01000001FFE1000646415445" -fflags +bitexact -f null -; test $$? -ne 0
MOV_STSD_V2_GEN = $(FFMPEG) -nostdin -v error  -filter_complex anullsrc=cl=stereo:r=96000 -t 0.01 -c:a pcm_s16be -threads 1 -flags +bitexact -fflags +bitexact -movflags empty_moov+frag_keyframe -f mov -y
MOV_STSD_V2_PROBE = ffprobe$(PROGSSUF)$(EXESUF) -v error  -show_entries stream=sample_rate -print_format compact
fate-mov-stsd-v2-sample-rate-nan: CMD = run_with_patched_temp  "$(MOV_STSD_V2_GEN)" "$(MOV_STSD_V2_PROBE)" mov 489 "\\0177\\0370\\0000\\0000\\0000\\0000\\0000\\0000" ; test $$? -ne 0
fate-mov-stsd-v2-sample-rate-overflow: CMD = run_with_patched_temp  "$(MOV_STSD_V2_GEN)" "$(MOV_STSD_V2_PROBE)" mov 489 "\\0101\\0340\\0000\\0000\\0000\\0000\\0000\\0000" ; test $$? -ne 0
fate-mov-stsd-v2-sample-rate-negative: CMD = run_with_patched_temp  "$(MOV_STSD_V2_GEN)" "$(MOV_STSD_V2_PROBE)" mov 489 "\\0277\\0360\\0000\\0000\\0000\\0000\\0000\\0000" ; test $$? -ne 0
