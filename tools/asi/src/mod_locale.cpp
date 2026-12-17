// Runtime localized string table extension for .dsfcar car packages.
// See research/car-packages.md and research/asi.md.
//
// How Driver.exe 1.04 resolves localized strings (confirmed-static):
//   The string manager singleton ([0x0124A794]) holds two SLRR subtables:
//   primary at +0x14 and secondary at +0x20, each {SLRH*, SLRC*, SLRS*}.
//   Every lookup in the binary goes through three methods that all call
//   FUN_00835890(subtable, id) on +0x14 then +0x20 (verified: all 6 callers
//   of 0x00835890 live inside these three functions):
//     - 0x008352B0: LookupById(this, int id) -> const wchar_t*
//     - 0x00835320: LookupByWideStr(this, const wchar_t* s) -> parses L"ID:%d"
//     - 0x008353A0: LookupByStr(this, const char* s) -> calls 0x00835250 ("ID:<digits>")
//
// This module loads added UTF-8 strings from dsfcars\cars\strings.txt
// ("<id> <text>" per line, with \uXXXX / \\ escapes supported) into a sorted
// UTF-16LE table and hooks those three functions so vanilla strings always win
// and any miss falls back to the runtime table (language-independent, no
// copied Locale\<lang>\global.fchunk files needed).
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "patch.h"

namespace {

typedef const wchar_t*(__fastcall* SlrrFindFn)(void* subtable, void*, int id);
typedef uint8_t(__fastcall* ParseIdStrFn)(void* self, void*, const char* str, int* out_id);

const SlrrFindFn kSlrrFind = (SlrrFindFn)0x00835890;
const ParseIdStrFn kParseIdStr = (ParseIdStrFn)0x00835250;

struct StrEntry {
    uint32_t id;
    uint32_t offset;  // wchar_t index into g_pool
};

StrEntry* g_entries = nullptr;
uint32_t g_entry_count = 0;
uint32_t g_entry_cap = 0;
wchar_t* g_pool = nullptr;
uint32_t g_pool_len = 0;
uint32_t g_pool_cap = 0;
bool g_locale_hooked = false;

void locale_clear()
{
    if (g_entries) {
        HeapFree(GetProcessHeap(), 0, g_entries);
        g_entries = nullptr;
    }
    if (g_pool) {
        HeapFree(GetProcessHeap(), 0, g_pool);
        g_pool = nullptr;
    }
    g_entry_count = 0;
    g_entry_cap = 0;
    g_pool_len = 0;
    g_pool_cap = 0;
}

bool append_pool(const wchar_t* w, uint32_t len, uint32_t* out_off)
{
    uint32_t need = g_pool_len + len + 1;
    if (need > g_pool_cap) {
        uint32_t cap = g_pool_cap ? g_pool_cap * 2 : 4096;
        while (cap < need) cap *= 2;
        wchar_t* p = (wchar_t*)HeapAlloc(GetProcessHeap(), 0, cap * sizeof(wchar_t));
        if (!p) return false;
        if (g_pool) {
            memcpy(p, g_pool, g_pool_len * sizeof(wchar_t));
            HeapFree(GetProcessHeap(), 0, g_pool);
        }
        g_pool = p;
        g_pool_cap = cap;
    }
    *out_off = g_pool_len;
    memcpy(g_pool + g_pool_len, w, len * sizeof(wchar_t));
    g_pool[g_pool_len + len] = 0;
    g_pool_len += len + 1;
    return true;
}

bool append_entry(uint32_t id, const wchar_t* w, uint32_t len)
{
    if (g_entry_count == g_entry_cap) {
        uint32_t cap = g_entry_cap ? g_entry_cap * 2 : 256;
        StrEntry* e = (StrEntry*)HeapAlloc(GetProcessHeap(), 0, cap * sizeof(StrEntry));
        if (!e) return false;
        if (g_entries) {
            memcpy(e, g_entries, g_entry_count * sizeof(StrEntry));
            HeapFree(GetProcessHeap(), 0, g_entries);
        }
        g_entries = e;
        g_entry_cap = cap;
    }
    uint32_t off = 0;
    if (!append_pool(w, len, &off)) return false;
    g_entries[g_entry_count].id = id;
    g_entries[g_entry_count].offset = off;
    g_entry_count++;
    return true;
}

int hex_digit(wchar_t c)
{
    if (c >= L'0' && c <= L'9') return c - L'0';
    if (c >= L'a' && c <= L'f') return 10 + (c - L'a');
    if (c >= L'A' && c <= L'F') return 10 + (c - L'A');
    return -1;
}

// Decodes \uXXXX, \n, \r, \t, \\ in-place on a UTF-16LE buffer. Returns new length.
uint32_t unescape_wide(wchar_t* buf, uint32_t len)
{
    uint32_t out = 0;
    for (uint32_t i = 0; i < len; i++) {
        if (buf[i] == L'\\' && i + 1 < len) {
            wchar_t next = buf[i + 1];
            if (next == L'\\') {
                buf[out++] = L'\\';
                i++;
                continue;
            }
            if (next == L'n') {
                buf[out++] = L'\n';
                i++;
                continue;
            }
            if (next == L'r') {
                buf[out++] = L'\r';
                i++;
                continue;
            }
            if (next == L't') {
                buf[out++] = L'\t';
                i++;
                continue;
            }
            if (next == L'u' && i + 5 < len) {
                int h0 = hex_digit(buf[i + 2]);
                int h1 = hex_digit(buf[i + 3]);
                int h2 = hex_digit(buf[i + 4]);
                int h3 = hex_digit(buf[i + 5]);
                if (h0 >= 0 && h1 >= 0 && h2 >= 0 && h3 >= 0) {
                    buf[out++] = (wchar_t)((h0 << 12) | (h1 << 8) | (h2 << 4) | h3);
                    i += 5;
                    continue;
                }
            }
        }
        buf[out++] = buf[i];
    }
    return out;
}

int __cdecl cmp_entry(const void* a, const void* b)
{
    uint32_t ia = ((const StrEntry*)a)->id;
    uint32_t ib = ((const StrEntry*)b)->id;
    return (ia < ib) ? -1 : (ia > ib) ? 1 : 0;
}

uint32_t locale_load_file(const char* path)
{
    locale_clear();
    FILE* f = nullptr;
    if (fopen_s(&f, path, "rb") || !f) return 0;
    char line[2048];
    wchar_t wbuf[2048];
    int lineno = 0;
    while (fgets(line, sizeof line, f)) {
        lineno++;
        char* s = line;
        if (lineno == 1 && (uint8_t)s[0] == 0xEF && (uint8_t)s[1] == 0xBB && (uint8_t)s[2] == 0xBF) s += 3;
        while (*s == ' ' || *s == '\t') s++;
        if (*s == '#' || *s == '\r' || *s == '\n' || !*s) continue;
        char* end = nullptr;
        unsigned long id = strtoul(s, &end, 10);
        if (end == s || (*end != ' ' && *end != '\t')) {
            dsf_log("locale: %s line %d: expected \"<id> <text>\"; skipped", path, lineno);
            continue;
        }
        // Single space or tab delimiter preserves any leading spaces in the string value.
        char* text = end + 1;
        size_t len = strcspn(text, "\r\n");
        text[len] = 0;
        int wlen = 0;
        if (len > 0) {
            wlen = MultiByteToWideChar(CP_UTF8, 0, text, (int)len, wbuf, (int)(sizeof wbuf / sizeof wbuf[0]) - 1);
            if (wlen <= 0) continue;
        }
        uint32_t ulen = unescape_wide(wbuf, (uint32_t)wlen);
        append_entry((uint32_t)id, wbuf, ulen);
    }
    fclose(f);
    if (g_entry_count > 1) {
        qsort(g_entries, g_entry_count, sizeof(StrEntry), cmp_entry);
        // Deduplicate sorted entries (keep first occurrence).
        uint32_t out = 1;
        for (uint32_t i = 1; i < g_entry_count; i++) {
            if (g_entries[i].id != g_entries[out - 1].id) g_entries[out++] = g_entries[i];
        }
        g_entry_count = out;
    }
    if (g_entry_count) dsf_log("locale: %u runtime strings from %s", g_entry_count, path);
    return g_entry_count;
}

const wchar_t* find_runtime(uint32_t id)
{
    if (!g_entry_count) return nullptr;
    uint32_t lo = 0, hi = g_entry_count;
    while (lo < hi) {
        uint32_t mid = lo + (hi - lo) / 2;
        if (g_entries[mid].id == id) return g_pool + g_entries[mid].offset;
        if (g_entries[mid].id < id)
            lo = mid + 1;
        else
            hi = mid;
    }
    return nullptr;
}

const wchar_t* vanilla_lookup(uint8_t* self, int id)
{
    if (!self) return nullptr;
    uint32_t* t1 = (uint32_t*)(self + 0x14);
    if (t1[0] && t1[1] && t1[2]) {
        const wchar_t* r = kSlrrFind(t1, nullptr, id);
        if (r) return r;
    }
    uint32_t* t2 = (uint32_t*)(self + 0x20);
    if (t2[0] && t2[1] && t2[2]) {
        const wchar_t* r = kSlrrFind(t2, nullptr, id);
        if (r) return r;
    }
    return nullptr;
}

// 0x008352B0: thiscall (self, int id) -> const wchar_t*
const wchar_t* __fastcall h_lookup_by_id(uint8_t* self, void*, int id)
{
    const wchar_t* r = vanilla_lookup(self, id);
    if (r) return r;
    return find_runtime((uint32_t)id);
}

// 0x00835320: thiscall (self, const wchar_t* str) -> const wchar_t*
// Vanilla parses str with swscanf(str, L"ID:%d", &id), then searches +0x14 and +0x20.
const wchar_t* __fastcall h_lookup_by_wstr(uint8_t* self, void*, const wchar_t* str)
{
    if (!str || str[0] != L'I' || str[1] != L'D' || str[2] != L':') return nullptr;
    const wchar_t* p = str + 3;
    while (*p == L' ' || *p == L'\t') p++;
    bool neg = false;
    if (*p == L'-') {
        neg = true;
        p++;
    } else if (*p == L'+') {
        p++;
    }
    if (*p < L'0' || *p > L'9') return nullptr;
    uint32_t v = 0;
    while (*p >= L'0' && *p <= L'9') {
        v = v * 10u + (uint32_t)(*p - L'0');
        p++;
    }
    int id = neg ? -(int)v : (int)v;
    return h_lookup_by_id(self, nullptr, id);
}

// 0x008353A0: thiscall (self, const char* str) -> const wchar_t*
// Vanilla parses str with FUN_00835250 ("ID:<digits>"), then searches +0x14 and +0x20.
const wchar_t* __fastcall h_lookup_by_str(uint8_t* self, void*, const char* str)
{
    int id = 0;
    if (kParseIdStr(self, nullptr, str, &id) != 1) return nullptr;
    return h_lookup_by_id(self, nullptr, id);
}

// Verified prologues from Driver.exe 1.04 (`uv run dsff xref dis`):
//   0x008352B0: push esi; mov esi, ecx; xor eax, eax; lea ecx, [esi+0x14]
//   0x00835320: push ecx; mov eax, [esp+8]; push esi; mov esi, ecx
//   0x008353A0: push ecx; push esi; mov esi, ecx; mov ecx, [esp+0xc]
const uint8_t kByIdExpect[] = {0x56, 0x8B, 0xF1, 0x33, 0xC0, 0x8D, 0x4E, 0x14};
const uint8_t kByWstrExpect[] = {0x51, 0x8B, 0x44, 0x24, 0x08, 0x56, 0x8B, 0xF1};
const uint8_t kByStrExpect[] = {0x51, 0x56, 0x8B, 0xF1, 0x8B, 0x4C, 0x24, 0x0C};

}  // namespace

void mod_locale_init()
{
    char base[MAX_PATH];
    DWORD n = GetModuleFileNameA(nullptr, base, MAX_PATH);
    if (n && n < MAX_PATH) {
        char* slash = strrchr(base, '\\');
        if (slash) slash[1] = 0;
        char rel[MAX_PATH], path[MAX_PATH];
        cfg_str("locale", "strings_list", "dsfcars\\cars\\strings.txt", rel, sizeof rel);
        _snprintf_s(path, sizeof path, _TRUNCATE, "%s%s", base, rel);
        locale_load_file(path);
    }
    Hook hooks[3] = {
        {0x008352B0, (void*)h_lookup_by_id, sizeof kByIdExpect, {}, false},
        {0x00835320, (void*)h_lookup_by_wstr, sizeof kByWstrExpect, {}, false},
        {0x008353A0, (void*)h_lookup_by_str, sizeof kByStrExpect, {}, false},
    };
    memcpy(hooks[0].old, kByIdExpect, sizeof kByIdExpect);
    memcpy(hooks[1].old, kByWstrExpect, sizeof kByWstrExpect);
    memcpy(hooks[2].old, kByStrExpect, sizeof kByStrExpect);
    if (!hooks_match("locale: string lookup", hooks, 3)) {
        dsf_log("locale: 008352B0/00835320/008353A0 are not the vanilla code; runtime strings off");
        return;
    }
    if (!apply_hooks("locale: string lookup", hooks, 3)) return;
    g_locale_hooked = true;
    dsf_log("locale: 008352B0/00835320/008353A0 hooked (%u runtime strings)", g_entry_count);
}

#ifdef DSF_OFFLINE_TEST
int mod_locale_selftest(const char* dir)
{
    int fail = 0;
#define LC_CHECK(c)                                                        \
    do {                                                                   \
        if (!(c)) {                                                        \
            printf("FAIL %s:%d %s\n", __FILE__, __LINE__, #c);             \
            fail++;                                                        \
        }                                                                  \
    } while (0)

    LC_CHECK(g_locale_hooked);
    char path[MAX_PATH];
    _snprintf_s(path, sizeof path, _TRUNCATE, "%s\\strings_test.txt", dir);
    FILE* f = nullptr;
    if (!fopen_s(&f, path, "wb") && f) {
        const char* data =
            "# runtime strings test\n"
            "700001 REVENT\xC3\x93N\n"
            "700000 BMW\n"
            "900256 \\u0100\n"
            "700000 DUPLICATE_IGNORED\n"
            "badline\n";
        fwrite(data, 1, strlen(data), f);
        fclose(f);
    }
    LC_CHECK(locale_load_file(path) == 3);

    // Fake string table object with one vanilla SLRR subtable at +0x14 (ID 242768 -> "NISSAN").
    static uint32_t slrh[1] = {1};
    static uint32_t slrc[2] = {0, 242768};
    static wchar_t slrs[] = L"NISSAN";
    uint8_t mgr[0x30] = {};
    *(void**)(mgr + 0x14) = slrh;
    *(void**)(mgr + 0x18) = slrc;
    *(void**)(mgr + 0x1C) = slrs;

    typedef const wchar_t*(__fastcall * ByIdFn)(void*, void*, int);
    typedef const wchar_t*(__fastcall * ByWstrFn)(void*, void*, const wchar_t*);
    typedef const wchar_t*(__fastcall * ByStrFn)(void*, void*, const char*);
    ByIdFn by_id = (ByIdFn)0x008352B0;
    ByWstrFn by_wstr = (ByWstrFn)0x00835320;
    ByStrFn by_str = (ByStrFn)0x008353A0;

    // Vanilla lookup still wins.
    const wchar_t* s = by_id(mgr, nullptr, 242768);
    LC_CHECK(s && wcscmp(s, L"NISSAN") == 0);
    s = by_str(mgr, nullptr, "ID:242768");
    LC_CHECK(s && wcscmp(s, L"NISSAN") == 0);
    s = by_wstr(mgr, nullptr, L"ID:242768");
    LC_CHECK(s && wcscmp(s, L"NISSAN") == 0);

    // Runtime strings resolve through all three entry points.
    s = by_id(mgr, nullptr, 700000);
    LC_CHECK(s && wcscmp(s, L"BMW") == 0);
    s = by_str(mgr, nullptr, "ID:700001");
    LC_CHECK(s && s[0] == L'R' && s[6] == 0x00D3 && s[7] == L'N' && s[8] == 0);
    s = by_wstr(mgr, nullptr, L"ID:900256");
    LC_CHECK(s && s[0] == 0x0100 && s[1] == 0);
    // Missing IDs and non-ID strings return nullptr.
    LC_CHECK(by_id(mgr, nullptr, 999999) == nullptr);
    LC_CHECK(by_str(mgr, nullptr, "BMW") == nullptr);
    LC_CHECK(by_wstr(mgr, nullptr, L"BMW") == nullptr);
    // Empty/unloaded vanilla subtables still resolve runtime strings.
    uint8_t empty_mgr[0x30] = {};
    s = by_str(empty_mgr, nullptr, "ID:700000");
    LC_CHECK(s && wcscmp(s, L"BMW") == 0);

    locale_clear();
    DeleteFileA(path);
    printf("locale selftest: %d failures\n", fail);
    return fail;
#undef LC_CHECK
}
#endif
