// DSFZ v2 Zstandard decompression declarations and reversible in-place F1 CHNK unfilter.
// See research/dsfz.md for the wire format and F1 transform specification.
#pragma once

#include <stddef.h>
#include <stdint.h>

extern "C" {
typedef struct ZSTD_DCtx_s ZSTD_DCtx;
ZSTD_DCtx* ZSTD_createDCtx(void);
size_t ZSTD_freeDCtx(ZSTD_DCtx* dctx);
size_t ZSTD_decompressDCtx(ZSTD_DCtx* dctx, void* dst, size_t dstCapacity, const void* src, size_t srcSize);
unsigned ZSTD_isError(size_t result);
}

// Reusable scratch buffer callback (e.g. mod_archive's g_comp_buf) so F1 leaf
// unfiltering adds zero extra peak RAM after ZSTD_decompressDCtx completes.
// If nullptr is passed to zstd_unfilter_f1, a temporary buffer is allocated and freed.
struct F1Scratch {
    uint8_t* (*ensure)(void* ctx, size_t need);
    void* ctx;
};

// Reverses the F1 CHNK pre-filter in place over [buf, buf + size).
// Transforms DXTC (BC1/BC3 split2), VXDT (stride-transposed byte delta using
// sibling VXHD.stride), and IXDT (u16 delta + ZigZag + byte-split using sibling
// IXHD.index_size == 2). Rejects malformed CHNK headers, out-of-bounds spans,
// LZW-compressed containers, or excessive nesting depth (> 16).
bool zstd_unfilter_f1(uint8_t* buf, size_t size, F1Scratch* scratch = nullptr);
