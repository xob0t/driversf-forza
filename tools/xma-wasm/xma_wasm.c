/* Minimal FFmpeg libavcodec XMA1/XMA2 -> PCM16 WAV decoder for Emscripten WASM.
 *
 * Matches vgmstream's FSB4 XMA2 decoding path:
 *   - 34-byte XMA2WAVEFORMATEX extradata (vgmstream ffmpeg_decoder_utils.c:ffmpeg_make_riff_xma2)
 *   - 2048-byte XMA packets fed to FFmpeg libavcodec (AV_CODEC_ID_XMA2 / AV_CODEC_ID_XMA1)
 *   - Float-to-int16 conversion matching vgmstream sbuf.c CONV_FLT_S16:
 *     clamp16((int)(x * 32767.0f))
 *   - Standard 44-byte little-endian PCM16 RIFF WAVE output of exact `num_samples` frames.
 */

#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include <libavcodec/avcodec.h>
#include <libavutil/channel_layout.h>
#include <libavutil/error.h>
#include <libavutil/log.h>
#include <libavutil/mem.h>
#include <libavutil/samplefmt.h>

#ifdef __EMSCRIPTEN__
#include <emscripten/emscripten.h>
#define XMA_EXPORT EMSCRIPTEN_KEEPALIVE
#else
#define XMA_EXPORT
#endif

static void put_u16le(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)(v & 0xFFu);
    p[1] = (uint8_t)((v >> 8) & 0xFFu);
}

static void put_u32le(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xFFu);
    p[1] = (uint8_t)((v >> 8) & 0xFFu);
    p[2] = (uint8_t)((v >> 16) & 0xFFu);
    p[3] = (uint8_t)((v >> 24) & 0xFFu);
}

static uint32_t xma2_speaker_mask(int channels) {
    switch (channels) {
        case 1: return 0x04u;
        case 2: return 0x01u | 0x02u;
        case 3: return 0x01u | 0x02u | 0x08u;
        case 4: return 0x01u | 0x02u | 0x10u | 0x20u;
        case 5: return 0x01u | 0x02u | 0x08u | 0x10u | 0x20u;
        case 6: return 0x01u | 0x02u | 0x04u | 0x08u | 0x10u | 0x20u;
        case 7: return 0x01u | 0x02u | 0x04u | 0x08u | 0x10u | 0x20u | 0x100u;
        case 8: return 0x01u | 0x02u | 0x04u | 0x08u | 0x10u | 0x20u | 0x40u | 0x80u;
        default: return 0u;
    }
}

static inline int16_t flt_to_s16(float x) {
    /* Matches vgmstream sbuf.c CONV_FLT_S16: clamp16((int)(x * 32767.0f)),
     * with float-side bounds so WASM i32.trunc_f32_s can never trap on NaN/Inf. */
    float scaled = x * 32767.0f;
    if (scaled >= 32767.0f) return 32767;
    if (scaled <= -32768.0f) return -32768;
    if (!(scaled == scaled)) return 0;
    return (int16_t)(int)scaled;
}

static int drain_frames(
    AVCodecContext *ctx,
    AVFrame *frame,
    int16_t *pcm,
    int channels,
    int num_samples,
    int *written
) {
    while (*written < num_samples) {
        int ret = avcodec_receive_frame(ctx, frame);
        if (ret == AVERROR(EAGAIN) || ret == AVERROR_EOF) {
            return 0;
        }
        if (ret < 0) {
            return ret;
        }
        if (frame->format != AV_SAMPLE_FMT_FLTP ||
            frame->ch_layout.nb_channels < channels ||
            !frame->extended_data) {
            av_frame_unref(frame);
            return AVERROR_INVALIDDATA;
        }
        int n = frame->nb_samples;
        if (*written + n > num_samples) {
            n = num_samples - *written;
        }
        if (n > 0) {
            if (channels == 1) {
                const float *src = (const float *)frame->extended_data[0];
                if (!src) {
                    av_frame_unref(frame);
                    return AVERROR_INVALIDDATA;
                }
                int16_t *dst = pcm + *written;
                for (int s = 0; s < n; s++) {
                    dst[s] = flt_to_s16(src[s]);
                }
            } else {
                for (int ch = 0; ch < channels; ch++) {
                    if (!frame->extended_data[ch]) {
                        av_frame_unref(frame);
                        return AVERROR_INVALIDDATA;
                    }
                }
                for (int ch = 0; ch < channels; ch++) {
                    const float *src = (const float *)frame->extended_data[ch];
                    int16_t *dst = pcm + (*written) * channels + ch;
                    for (int s = 0; s < n; s++) {
                        dst[s * channels] = flt_to_s16(src[s]);
                    }
                }
            }
            *written += n;
        }
        av_frame_unref(frame);
    }
    return 0;
}

XMA_EXPORT uint8_t *xma_alloc(uint32_t size) {
    return (uint8_t *)malloc(size ? size : 1u);
}

XMA_EXPORT void xma_free(void *ptr) {
    free(ptr);
}

XMA_EXPORT uint8_t *xma_decode_subsong_wav(
    const uint8_t *xma_data,
    uint32_t xma_size,
    int channels,
    int sample_rate,
    int num_samples,
    int is_xma1,
    uint32_t *out_wav_size
) {
    if (out_wav_size) {
        *out_wav_size = 0;
    }
    if (!xma_data || xma_size == 0 || channels < 1 || channels > 8 ||
        sample_rate <= 0 || num_samples <= 0 || !out_wav_size) {
        return NULL;
    }

    av_log_set_level(AV_LOG_QUIET);

    const AVCodec *codec = avcodec_find_decoder(is_xma1 ? AV_CODEC_ID_XMA1 : AV_CODEC_ID_XMA2);
    if (!codec) {
        return NULL;
    }

    AVCodecContext *ctx = avcodec_alloc_context3(codec);
    AVPacket *pkt = NULL;
    AVFrame *frame = NULL;
    uint8_t *wav = NULL;
    if (!ctx) {
        return NULL;
    }

    ctx->sample_rate = sample_rate;
    ctx->bits_per_coded_sample = 16;
    ctx->block_align = 2048;

    uint32_t speakers = xma2_speaker_mask(channels);
    if (speakers) {
        av_channel_layout_from_mask(&ctx->ch_layout, speakers);
    } else {
        av_channel_layout_default(&ctx->ch_layout, channels);
    }

    int streams = (channels + 1) / 2;
    if (!is_xma1) {
        const int extradata_size = 34;
        uint8_t *extra = (uint8_t *)av_mallocz((size_t)extradata_size + AV_INPUT_BUFFER_PADDING_SIZE);
        if (!extra) {
            goto fail;
        }
        uint32_t block_size = 0x8000u;
        uint32_t block_count = (xma_size + block_size - 1u) / block_size;
        uint32_t bytecount = (uint32_t)num_samples * (uint32_t)channels * 2u;

        put_u16le(extra + 0x00, (uint16_t)streams);
        put_u32le(extra + 0x02, speakers);
        put_u32le(extra + 0x06, bytecount);
        put_u32le(extra + 0x0a, block_size);
        /* +0x0e..+0x1d: play_begin, play_length, loop_begin, loop_length = 0 */
        extra[0x1e] = 0; /* loop_count */
        extra[0x1f] = 4; /* encoder_version */
        put_u16le(extra + 0x20, (uint16_t)block_count);

        ctx->extradata = extra;
        ctx->extradata_size = extradata_size;
    } else {
        int extradata_size = 8 + 20 * streams;
        uint8_t *extra = (uint8_t *)av_mallocz((size_t)extradata_size + AV_INPUT_BUFFER_PADDING_SIZE);
        if (!extra) {
            goto fail;
        }
        put_u16le(extra + 0x00, 0x10D6u); /* encoder options */
        put_u16le(extra + 0x02, 0u);      /* largest skip */
        put_u16le(extra + 0x04, (uint16_t)streams);
        extra[0x06] = 0; /* loop_count */
        extra[0x07] = 2; /* version */
        for (int i = 0; i < streams; i++) {
            int stream_ch = channels / streams + ((channels % 2 != 0 && i + 1 != streams) ? 1 : 0);
            uint16_t spk = 0;
            if (i == 0) spk = (stream_ch == 1) ? 0x0001u : 0x0201u;
            else if (i == 1) spk = (stream_ch == 1) ? 0x0004u : 0x0804u;
            else if (i == 2) spk = (stream_ch == 1) ? 0x0040u : 0x8040u;
            uint8_t *st = extra + 8 + 20 * i;
            put_u32le(st + 0x00, (uint32_t)(sample_rate * stream_ch / 2));
            put_u32le(st + 0x04, (uint32_t)sample_rate);
            st[0x11] = (uint8_t)stream_ch;
            put_u16le(st + 0x12, spk);
        }
        ctx->extradata = extra;
        ctx->extradata_size = extradata_size;
    }

    if (avcodec_open2(ctx, codec, NULL) < 0) {
        goto fail;
    }

    pkt = av_packet_alloc();
    frame = av_frame_alloc();
    if (!pkt || !frame) {
        goto fail;
    }

    uint64_t data_bytes_u64 = (uint64_t)num_samples * (uint64_t)channels * 2ull;
    if (data_bytes_u64 > 0x7FFFFFFFull - 44ull) {
        goto fail;
    }
    uint32_t data_bytes = (uint32_t)data_bytes_u64;
    uint32_t wav_size = 44u + data_bytes;
    wav = (uint8_t *)malloc(wav_size);
    if (!wav) {
        goto fail;
    }

    /* Standard 44-byte RIFF WAVE PCM16 header */
    memcpy(wav + 0, "RIFF", 4);
    put_u32le(wav + 4, 36u + data_bytes);
    memcpy(wav + 8, "WAVE", 4);
    memcpy(wav + 12, "fmt ", 4);
    put_u32le(wav + 16, 16u);
    put_u16le(wav + 20, 1u);
    put_u16le(wav + 22, (uint16_t)channels);
    put_u32le(wav + 24, (uint32_t)sample_rate);
    put_u32le(wav + 28, (uint32_t)sample_rate * (uint32_t)channels * 2u);
    put_u16le(wav + 32, (uint16_t)(channels * 2));
    put_u16le(wav + 34, 16u);
    memcpy(wav + 36, "data", 4);
    put_u32le(wav + 40, data_bytes);

    int16_t *pcm = (int16_t *)(wav + 44);
    int written = 0;

    uint32_t off = 0;
    while (off < xma_size && written < num_samples) {
        uint32_t chunk = xma_size - off;
        if (chunk > 2048u) {
            chunk = 2048u;
        }
        if (av_new_packet(pkt, (int)chunk) < 0) {
            goto fail;
        }
        memcpy(pkt->data, xma_data + off, chunk);
        off += chunk;

        int sret = avcodec_send_packet(ctx, pkt);
        if (sret == AVERROR(EAGAIN)) {
            /* Per FFmpeg's send/receive contract, EAGAIN means the packet was not accepted;
             * drain buffered frames and resend the same packet before releasing it. */
            drain_frames(ctx, frame, pcm, channels, num_samples, &written);
            if (written < num_samples) {
                sret = avcodec_send_packet(ctx, pkt);
            }
        }
        av_packet_unref(pkt);
        if (sret < 0) {
            continue;
        }
        drain_frames(ctx, frame, pcm, channels, num_samples, &written);
    }

    if (written < num_samples) {
        int fret = avcodec_send_packet(ctx, NULL);
        if (fret == AVERROR(EAGAIN)) {
            drain_frames(ctx, frame, pcm, channels, num_samples, &written);
            if (written < num_samples) {
                fret = avcodec_send_packet(ctx, NULL);
            }
        }
        if (fret == 0) {
            drain_frames(ctx, frame, pcm, channels, num_samples, &written);
        }
    }

    if (written < num_samples) {
        memset(pcm + (size_t)written * (size_t)channels, 0,
               (size_t)(num_samples - written) * (size_t)channels * sizeof(int16_t));
    }

    av_packet_free(&pkt);
    av_frame_free(&frame);
    avcodec_free_context(&ctx);

    *out_wav_size = wav_size;
    return wav;

fail:
    free(wav);
    av_packet_free(&pkt);
    av_frame_free(&frame);
    avcodec_free_context(&ctx);
    return NULL;
}
