/* Deskpal text guest. No libc, WASI, filesystem, clock, or callbacks.
 * ABI: five little-endian u32 results followed by data and optional UTF-8 query.
 * read: count, start, match (UINT32_MAX if none), byte start, byte end.
 * write: encode scalar values in place, report byte count in result[4]. */
typedef unsigned int u32;
typedef unsigned char byte;
#define CAP (1024u * 1024u)
#define NONE (~0u)
static struct {
    u32 result[5];
    byte data[CAP * 4 + 1024];
} frame;
static u32 positions[CAP + 1];
static u32 prefix[1024];

u32 buffer(void) { return (u32)&frame; }

static int encode(u32 n) {
    if (n % 4 || n > CAP * 4) return 1;
    byte *b = frame.data;
    u32 end = 0;
    for (u32 i = 0; i < n; i += 4) {
        u32 c = b[i] | b[i+1]<<8 | b[i+2]<<16 | (u32)b[i+3]<<24;
        if (c > 0x10ffff || (c >= 0xd800 && c <= 0xdfff)) return 1;
        if (c < 128) { b[end++] = c; continue; }
        if (c >= 0x10000) {
            b[end++] = 0xf0 | (c >> 18);
            b[end++] = 0x80 | ((c >> 12) & 63);
        } else if (c >= 0x800) b[end++] = 0xe0 | (c >> 12);
        if (c >= 0x800) b[end++] = 0x80 | ((c >> 6) & 63);
        else b[end++] = 0xc0 | (c >> 6);
        b[end++] = 0x80 | (c & 63);
    }
    if (end > CAP) return 2;
    frame.result[4] = end;
    return 0;
}

/* Validate the full UTF-8 stream even when the requested page is tiny. */
static int index_text(u32 n, u32 *count) {
    byte *b = frame.data;
    u32 total = 0;
    for (u32 i = 0; i < n;) {
        positions[total++] = i;
        u32 c = b[i++];
        if (c < 128) continue;
        if (c < 0xc2 || c > 0xf4) return 1;
        u32 more = c < 0xe0 ? 1 : c < 0xf0 ? 2 : 3;
        if (i + more > n) return 1;
        if ((c == 0xe0 && b[i] < 0xa0) || (c == 0xed && b[i] >= 0xa0) ||
            (c == 0xf0 && b[i] < 0x90) || (c == 0xf4 && b[i] >= 0x90)) return 1;
        while (more--) if ((b[i++] & 0xc0) != 0x80) return 1;
    }
    positions[total] = n;
    *count = total;
    return 0;
}

/* KMP bounds the work for repeated prefixes. Queries come from strict UTF-8. */
static u32 find(u32 n, u32 start, u32 qlen) {
    byte *q = frame.data + n;
    for (u32 i = 1, j = 0; i < qlen; i++) {
        while (j && q[i] != q[j]) j = prefix[j-1];
        if (q[i] == q[j]) j++;
        prefix[i] = j;
    }
    for (u32 i = positions[start], j = 0; i < n; i++) {
        while (j && frame.data[i] != q[j]) j = prefix[j-1];
        if (frame.data[i] == q[j]) j++;
        if (j == qlen) {
            u32 offset = i+1-qlen;
            while (positions[start] < offset) start++;
            return start;
        }
    }
    return NONE;
}

int run(u32 write, u32 n, u32 qlen, u32 start, u32 limit, u32 chars) {
    if (write == 1) return encode(n);
    if (write || n > CAP || limit < 1 || limit > 8000 || qlen > 1024 ||
        chars > 256 || chars > qlen || (!!chars != !!qlen)) return 2;
    u32 total;
    if (index_text(n, &total)) return 1;
    u32 match = NONE;
    if (qlen) {
        if (start <= total) match = find(n, start, qlen);
        if (match == NONE) start = total;
        else {
            if (limit < chars) limit = chars;
            u32 pad = (limit - chars) / 2;
            if (pad > 256) pad = 256;
            if (match - start > pad) start = match - pad;
        }
    } else if (start > total) return 2;
    u32 end = start + limit;
    frame.result[0] = total;
    frame.result[1] = start;
    frame.result[2] = match;
    frame.result[3] = positions[start];
    frame.result[4] = positions[end < total ? end : total];
    return 0;
}
