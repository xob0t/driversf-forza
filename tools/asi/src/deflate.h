// Minimal RFC 1951 raw DEFLATE inflater and IEEE 802.3 CRC-32 for compressed
// car.sp packages (DSFZ v1). Zero heap allocation, strict bounds checking.
#pragma once

#include <stddef.h>
#include <stdint.h>

// Inflates a raw DEFLATE stream (RFC 1951, no zlib/gzip wrapper) from [src, src+src_len)
// into [dst, dst+dst_cap). On success writes the decoded byte count to *out_len (if non-null)
// and returns true only when the final block completes and all input bytes are consumed.
bool inflate_raw(const uint8_t* src, size_t src_len, uint8_t* dst, size_t dst_cap, size_t* out_len);

// Standard IEEE 802.3 CRC-32 (polynomial 0xEDB88320, matching Python's zlib.crc32).
uint32_t crc32_ieee(const uint8_t* data, size_t len);
