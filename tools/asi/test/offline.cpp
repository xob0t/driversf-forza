// Offline check of dsfcars.asi patches: maps Driver.exe's image at 0x00400000
// in this process (built at another base), runs every module's init against
// it, and exercises the garage hooks that need no game state. Nothing of the
// game runs, so this only proves that every expected byte matches, the
// patches land, and the pure hooks behave. A first child changes one byte of
// three all-or-nothing patch sets and checks that none of each set lands.
//
//   tools\asi\build.ps1 -Test   ->  out\asi\offline.exe <Driver.exe>
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <string.h>

#include "../src/patch.h"
#include "../src/shared.h"

void dsf_core_init();
#define DSF_MODULE(name) void mod_##name##_init();
#include "../src/modules.h"
#undef DSF_MODULE
int mod_hands_selftest();
int mod_dash_selftest();
int mod_garage_keys_selftest();
int mod_garage_lists_selftest();
int mod_hud_cards_selftest();
int mod_archive_pkg_selftest(const char* dir);
int mod_locale_selftest(const char* dir);
int mod_lua_bootstrap_selftest(const char* dir);
int mod_traffic_selftest();
int mod_rear_hubs_selftest();
int mod_popup_lamps_selftest();
int mod_headlights_selftest();
long mod_render_dropped();
uint32_t mod_render_submodel_overflow_allocs();
uint32_t mod_render_submodel_slabs();

static int failures = 0;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s:%d %s\n", __FILE__, __LINE__, #c); failures++; } } while (0)

static bool map_image(const char* path)
{
    HANDLE f = CreateFileA(path, GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, 0, nullptr);
    if (f == INVALID_HANDLE_VALUE) { printf("can't open %s\n", path); return false; }
    DWORD size = GetFileSize(f, nullptr), got = 0;
    BYTE* file = (BYTE*)VirtualAlloc(nullptr, size, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    ReadFile(f, file, size, &got, nullptr);
    CloseHandle(f);
    IMAGE_NT_HEADERS32* nt = (IMAGE_NT_HEADERS32*)(file + ((IMAGE_DOS_HEADER*)file)->e_lfanew);
    // The parent reserved the range before this process started (see main).
    BYTE* base = (BYTE*)VirtualAlloc((void*)0x00400000, nt->OptionalHeader.SizeOfImage, MEM_COMMIT,
                                     PAGE_EXECUTE_READWRITE);
    if (base != (BYTE*)0x00400000) { printf("0x00400000 is taken (%p)\n", base); return false; }
    memcpy(base, file, nt->OptionalHeader.SizeOfHeaders);
    IMAGE_SECTION_HEADER* s = IMAGE_FIRST_SECTION(nt);
    for (int i = 0; i < nt->FileHeader.NumberOfSections; i++)
        memcpy(base + s[i].VirtualAddress, file + s[i].PointerToRawData,
               min(s[i].SizeOfRawData, s[i].Misc.VirtualSize));
    return true;
}

// Runs the narrow branch's end of FUN_007215E0 (0x007216BE: the length check,
// then the tail: store the length at [edi+0x84], [ebp+0x10] = length - 1, pop
// edi/esi/ebp, ret 4) with the registers its loop leaves: esi the string, ecx
// the byte count with the terminator, dl the OR of the bytes. Returns the length.
#pragma warning(push)
#pragma warning(disable : 4731)  // ebp is saved and restored around the jump
static int text_len(const char* s)
{
    static int ctx[0x88 / 4 + 1];
    static int frame[8];
    int len = 0;
    unsigned char orv = 0;
    for (const char* p = s;; p++) {
        len++;
        orv |= (unsigned char)*p;
        if (!*p) break;
    }
    ctx[0x84 / 4] = -1;
    __asm {
        push ebx
        push 0
        lea eax, back
        push eax
        push ebp
        push esi
        push edi
        mov esi, s
        mov ecx, len
        mov dl, orv
        lea edi, ctx
        lea ebp, frame
        mov eax, 0x007216BE
        jmp eax
    back:
        pop ebx
    }
    return ctx[0x84 / 4];
}
#pragma warning(pop)

// The text key FUN_00724850 (thiscall: key, text): {text, 0, length, hash}.
static int text_key(const char* s)
{
    typedef void(__fastcall * KeyFn)(int* key, void*, const char* text);
    int key[4] = {0, 0, -1, 0};
    ((KeyFn)0x00724850)(key, nullptr, s);
    return key[2];
}

typedef int* (__fastcall* SlotFn)(void* self, void* edx, int id);
typedef unsigned (__fastcall* TestFn)(void* self, void* edx, int id, unsigned bit);
typedef void (__fastcall* SetFn)(void* self, void* edx, int id);

// Lua heap: the lua_Alloc that lua_newstate now gets (the patched push at
// 0x005E7DB7) in front of a stand-in for the game's arena allocator (the real
// one, FUN_005E4AB0, needs the game's CRT): a 64 KB bump arena registered as
// heap 3 that fails when full. Blocks come from the arena until it is full,
// then from the overflow heap; reallocs move them with their contents, frees
// go to the owner.
static unsigned char g_arena[0x10000];
static unsigned g_arena_top;
static int g_arena_frees;

static void* __cdecl fake_arena_alloc(void*, void* ptr, size_t osize, size_t nsize)
{
    if (nsize == 0) { g_arena_frees++; return nullptr; }
    if (ptr && nsize <= osize) return ptr;
    if (g_arena_top + nsize > sizeof g_arena) {
        if (osize == 0 && nsize <= 1024 && g_arena_frees >= 100) g_arena_top = 0x40;   // all freed: start over
        else return nullptr;
    }
    void* p = g_arena + g_arena_top;
    g_arena_top += (unsigned)((nsize + 15) & ~15u);
    if (ptr) memcpy(p, ptr, osize);
    return p;
}

static void lua_heap_test()
{
    typedef void*(__cdecl * AllocFn)(void* ud, void* ptr, size_t osize, size_t nsize);
    static void* mgr[8];
    unsigned saved_mgr = *(unsigned*)0x012536AC;
    BYTE saved_vanilla[5];
    memcpy(saved_vanilla, (void*)0x005E4AB0, 5);
    *(BYTE*)0x005E4AB0 = 0xE9;   // the game's allocator -> the stand-in
    *(int*)0x005E4AB1 = (int)((size_t)fake_arena_alloc - (0x005E4AB0 + 5));
    *(unsigned*)(g_arena + 4) = sizeof g_arena;   // arena header: +4 size
    g_arena_top = 0x40;
    mgr[3] = g_arena;
    *(unsigned*)0x012536AC = (unsigned)(size_t)mgr;
    auto in_arena = [](void* p) { return (unsigned char*)p >= g_arena && (unsigned char*)p < g_arena + sizeof g_arena; };
    AllocFn alloc = (AllocFn)(size_t)*(unsigned*)0x005E7DB8;
    CHECK(*(BYTE*)0x005E7DB7 == 0x68 && (size_t)alloc != 0x005E4AB0);
    CHECK(*(BYTE*)0x005E4C05 == 0x68 && *(unsigned*)0x005E4C06 == 32u << 20);   // arena_mb=32
    void* blocks[160];
    int inside = 0, outside = 0;
    for (int i = 0; i < 160; i++) {
        blocks[i] = alloc(nullptr, nullptr, 0, 1024);
        CHECK(blocks[i] != nullptr);
        if (!blocks[i]) return;
        memset(blocks[i], i, 1024);
        (in_arena(blocks[i]) ? inside : outside)++;
    }
    CHECK(inside == 63 && outside == 97 && in_arena(blocks[0]) && !in_arena(blocks[159]));
    // An arena block that the arena can't grow moves out, with its bytes.
    void* grown = alloc(nullptr, blocks[1], 1024, 0x8000);
    CHECK(grown && !in_arena(grown) && ((unsigned char*)grown)[1023] == 1 && g_arena_frees == 1);
    blocks[1] = grown;
    void* shrunk = alloc(nullptr, blocks[159], 1024, 16);   // an overflow block shrinks where it is
    CHECK(shrunk && !in_arena(shrunk) && ((unsigned char*)shrunk)[15] == 159);
    blocks[159] = shrunk;
    bool kept = true;
    for (int i = 2; i < 159; i++) kept &= ((unsigned char*)blocks[i])[512] == (unsigned char)i;
    CHECK(kept);
    for (int i = 0; i < 160; i++) {
        size_t n = i == 1 ? 0x8000 : i == 159 ? 16 : 1024;
        CHECK(alloc(nullptr, blocks[i], n, 0) == nullptr);
    }
    CHECK(g_arena_frees == 1 + 62);   // the arena saw only its own blocks' frees
    g_arena_frees = 100;
    void* again = alloc(nullptr, nullptr, 0, 1024);   // the arena has room again
    CHECK(again && in_arena(again));
    alloc(nullptr, again, 1024, 0);
    memcpy((void*)0x005E4AB0, saved_vanilla, 5);
    *(unsigned*)0x012536AC = saved_mgr;
}

// The process heap usually sits inside 0x00400000..0x01DC0000 by the time
// main runs, so the test starts itself suspended and reserves the range in
// the child first.
static int spawn_child(const char* exe, const char* mode)
{
    char cmd[2 * MAX_PATH + 48], self[MAX_PATH];
    GetModuleFileNameA(nullptr, self, MAX_PATH);
    _snprintf_s(cmd, sizeof cmd, _TRUNCATE, "\"%s\" --child \"%s\" %s", self, exe, mode);
    STARTUPINFOA si = {sizeof si};
    PROCESS_INFORMATION pi;
    if (!CreateProcessA(self, cmd, nullptr, nullptr, FALSE, CREATE_SUSPENDED, nullptr, nullptr, &si, &pi)) {
        printf("CreateProcess failed (%lu)\n", GetLastError());
        return 2;
    }
    if (!VirtualAllocEx(pi.hProcess, (void*)0x00400000, 0x019C0000, MEM_RESERVE, PAGE_EXECUTE_READWRITE))
        printf("reserving 0x00400000 in the child failed (%lu)\n", GetLastError());
    ResumeThread(pi.hThread);
    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD code = 2;
    GetExitCodeProcess(pi.hProcess, &code);
    return (int)code;
}

// All-or-nothing patch sets: one changed byte at the last site of a set must
// leave its earlier sites as they were (as when another plugin got there first).
static int mismatch_test()
{
    *(BYTE*)0x008A459F ^= 0xFF;   // rear hubs: changed role field displacement
    *(BYTE*)0x0087D7F4 ^= 0xFF;   // popup lamps: changed beacon call displacement
    *(BYTE*)0x005988BE ^= 0xFF;   // headlights: changed InputMgr::Update call displacement (second site)
    *(BYTE*)0x008FC400 ^= 0xFF;   // archive: last replaced function ("open in memory")
    *(BYTE*)0x008353A0 ^= 0xFF;   // locale: last string-lookup function (LookupByStr)
    *(BYTE*)0x00711411 ^= 0xFF;   // garage: maker index read, late in the maker-group edits
    *(BYTE*)0x007118A5 ^= 0xFF;   // hud: card emblem site (checked after the picture-slot calls)
    *(BYTE*)0x00BB5A96 ^= 0xFF;   // render: the trap branch (checked after both push calls)
    static const BYTE kFakeSubmodelHook[5] = {0xE8, 0x44, 0x33, 0x22, 0x11};
    memcpy((void*)0x00BBBE9B, kFakeSubmodelHook, 5);   // render: submodel table already patched (e.g. DSF Enhanced)
    static const BYTE kFakeResArenaHook[5] = {0xE9, 0x55, 0x44, 0x33, 0x22};
    memcpy((void*)0x00BAEDB6, kFakeResArenaHook, 5);   // render: resource arena already patched (e.g. DSF Enhanced)
    static const BYTE kFakeHook[5] = {0xE8, 0x11, 0x22, 0x33, 0x44};
    memcpy((void*)0x005E7E04, kFakeHook, 5);   // lua: OpenScriptLoader call already patched (e.g. DriverNGHook)
#define DSF_MODULE(name) printf("init %s (changed sites)\n", #name); mod_##name##_init();
#include "../src/modules.h"
#undef DSF_MODULE
    CHECK(*(BYTE*)0x008A45B8 == 0x0F);                              // rear hubs: original jne
    CHECK(*(BYTE*)0x0087D7F3 == 0xE8 && *(BYTE*)0x0087D7F4 == (0x28 ^ 0xFF));  // popup lamps: stood down
    CHECK(*(BYTE*)0x00538570 == 0xE8 && *(int*)0x00538571 == 0x0027036B);      // headlights: first site left vanilla
    CHECK(*(BYTE*)0x005988BD == 0xE8 && *(BYTE*)0x005988BE == (0x4E ^ 0xFF));  // headlights: second site stood down
    CHECK(memcmp((void*)0x005E7E04, kFakeHook, 5) == 0);               // lua bootstrap: stood down cleanly
    CHECK(*(BYTE*)0x005E7DB7 == 0x68 && *(unsigned*)0x005E7DB8 != 0x005E4AB0);  // lua heap still applied
    CHECK(*(BYTE*)0x008FB340 == 0x8B && *(BYTE*)0x008FBE90 == 0x53);    // archive: no site replaced
    CHECK(*(BYTE*)0x008352B0 == 0x56 && *(BYTE*)0x00835320 == 0x51);    // locale: no site replaced
    CHECK(*(BYTE*)0x0085A9B2 == 0xEB);                                 // large_files is its own patch
    CHECK(*(unsigned*)(0x006C7D90 + 1) == 0x3728);                     // garage object size vanilla
    CHECK(*(unsigned*)(0x006C54C2 + 2) == 0x20FC && *(unsigned*)(0x006C57F3 + 2) == 0x31DC);  // groups vanilla
    CHECK(*(unsigned*)0x00E18B1C != 0x006C55A0);                       // big groups are their own set
    CHECK(*(unsigned*)(0x006C587C + 2) == 2201);                       // the list patch still applies
    CHECK(*(int*)0x0070D72B == (int)(0x00ADA7F0 - 0x0070D72F));        // hud: picture-slot calls vanilla
    CHECK(*(BYTE*)0x00B41BC4 == 0x8B && *(BYTE*)0x00B41BCA == 0xFF);   // hud: sprite3d draw site vanilla
    CHECK(*(BYTE*)0x006C6855 == 0xE8 && *(int*)0x006C6856 != (int)(0x006C40C0 - 0x006C685A));  // text sites on
    CHECK(*(int*)0x00BB5B4D == (int)(0x00BB5710 - 0x00BB5B51) &&
          *(int*)0x00BB5BB6 == (int)(0x00BB5710 - 0x00BB5BBA) &&
          *(int*)0x00BB7302 == (int)(0x00BB5710 - 0x00BB7306));        // render: the pushes vanilla
    CHECK(memcmp((void*)0x00BBBE9B, kFakeSubmodelHook, 5) == 0);       // render: submodel table stood down
    CHECK(memcmp((void*)0x00BAEDB6, kFakeResArenaHook, 5) == 0);       // render: resource arena stood down
    CHECK(*(BYTE*)0x00BAEDB2 == 0x85 && *(BYTE*)0x00BAEEF5 == 0x8B);   // render: both resource arena sites untouched
    CHECK(!render_resource_arena_stats().active);
    printf("%s (%d failures, changed sites)\n", failures ? "FAILED" : "ok", failures);
    return failures ? 1 : 0;
}

// DSF Enhanced's draw queue guard is in (its marker event exists): [render] stands
// down and leaves the trap branch and the three pushes as they are.
static int dsfe_test()
{
    char marker[64];
    wsprintfA(marker, "Local\\DSFEnhanced.DrawQueue.%lu", GetCurrentProcessId());
    HANDLE ev = CreateEventA(nullptr, TRUE, FALSE, marker);
    CHECK(ev != nullptr);
    mod_render_init();
    CHECK(memcmp((void*)0x00BB5A95, "\x90\x90\x90\x90\x90\x90", 6) != 0);  // trap branch kept
    CHECK(*(int*)0x00BB5B4D == (int)(0x00BB5710 - 0x00BB5B51) &&
          *(int*)0x00BB5BB6 == (int)(0x00BB5710 - 0x00BB5BBA) &&
          *(int*)0x00BB7302 == (int)(0x00BB5710 - 0x00BB7306));                // the pushes vanilla
    CHECK(*(BYTE*)0x00BBBE9B == 0xE8 && *(int*)0x00BBBE9C != (int)(0x008CCAA0 - 0x00BBBEA0));  // submodel table still active
    CHECK(render_resource_arena_stats().active && *(BYTE*)0x00BAEDB2 == 0x51 && *(BYTE*)0x00BAEEF5 == 0x89);  // resource arena still active
    CloseHandle(ev);
    printf("%s (%d failures, DSF Enhanced guard)\n", failures ? "FAILED" : "ok", failures);
    return failures ? 1 : 0;
}

int main(int argc, char** argv)
{
    if (argc < 2 || strcmp(argv[1], "--child") != 0) {
        char env_exe[4096];
        const char* exe = nullptr;
        if (argc > 1 && argv[1][0]) {
            exe = argv[1];
        } else {
            char game_dir[4096];
            DWORD n = GetEnvironmentVariableA("DSF_GAME_DIR", game_dir, sizeof game_dir);
            if (n > 0 && n < sizeof game_dir) {
                while (n > 0 && (game_dir[n - 1] == '\\' || game_dir[n - 1] == '/')) game_dir[--n] = 0;
                int wrote = _snprintf_s(env_exe, sizeof env_exe, _TRUNCATE, "%s\\Driver.exe", game_dir);
                if (wrote < 0) {
                    fprintf(stderr, "DSF_GAME_DIR path is too long\n");
                    return 2;
                }
                exe = env_exe;
            } else if (n >= sizeof game_dir) {
                fprintf(stderr, "DSF_GAME_DIR path is too long\n");
                return 2;
            } else {
                fprintf(stderr, "usage: offline.exe <path\\to\\Driver.exe> (or set DSF_GAME_DIR)\n");
                return 2;
            }
        }
        int mismatch = spawn_child(exe, "mismatch");
        int dsfe = spawn_child(exe, "dsfe");
        int normal = spawn_child(exe, "normal");   // last, so the log left behind is the normal run's
        return mismatch ? mismatch : dsfe ? dsfe : normal;
    }
    const char* exe = argv[2];
    if (!map_image(exe)) return 2;
    dsf_core_init();
    if (argc > 3 && strcmp(argv[3], "mismatch") == 0) return mismatch_test();
    if (argc > 3 && strcmp(argv[3], "dsfe") == 0) return dsfe_test();
#define DSF_MODULE(name) printf("init %s\n", #name); mod_##name##_init();
#include "../src/modules.h"
#undef DSF_MODULE

    // Flag list (FUN_00507CF0 find-or-insert, FUN_00507D30 test).
    static int list[0x38 / 4 + 0x130 * 2];
    memset(list, 0xFF, sizeof list);
    SlotFn slot = (SlotFn)0x00507CF0;
    TestFn test = (TestFn)0x00507D30;
    int* a = slot(list, nullptr, 100);
    CHECK(a == list + 0x38 / 4 && a[0] == 100);           // vanilla ID: vanilla list, first slot
    int* b = slot(list, nullptr, 500);
    CHECK(b && (b < list || b >= list + sizeof list / 4) && b[0] == 500);  // added ID: outside the block
    b[1] |= 2;
    CHECK(test(list, nullptr, 500, 1) == 1 && test(list, nullptr, 500, 0) == 0);
    CHECK(slot(list, nullptr, 500) == b);
    int* c = slot(list, nullptr, 310);                   // legacy entry already in the vanilla list wins
    CHECK(c != nullptr);
    list[0x38 / 4 + 2 * 5] = 320; list[0x38 / 4 + 2 * 5 + 1] = 1;
    CHECK(slot(list, nullptr, 320) == list + 0x38 / 4 + 10 && test(list, nullptr, 320, 0) == 1);
    CHECK(test(list, nullptr, 8000000, 0) == 1);      // save hooks active
    CHECK(test(list, nullptr, 8000000 + 1, 0) == 1);  // garage list active
    const unsigned groups = 256;  // shipped [garage] max_groups, queried by register.lua
    CHECK(test(list, nullptr, 8000000 + 0x1000 + groups, 0) == 1);
    CHECK(test(list, nullptr, 8000000 + 0x1000 + groups + 1, 0) == 0);
    CHECK(test(list, nullptr, 8000000 + 0x2000 + 999, 0) == 1);
    CHECK(test(list, nullptr, 8000000 + 0x2000 + 1000, 0) == 1);
    CHECK(test(list, nullptr, 8000000 + 0x2000 + 2200, 0) == 1);
    CHECK(test(list, nullptr, 8000000 + 0x2000 + 2201, 0) == 0);
    int* high = slot(list, nullptr, 2200);
    CHECK(high && high[0] == 2200 && high != b);
    high[1] = 3;
    CHECK(test(list, nullptr, 2200, 0) == 1 && test(list, nullptr, 2200, 1) == 1);
    CHECK(test(list, nullptr, 8000000 + 2, 0) == 0);           // [archive] packages=0: no car packages
    CHECK(test(list, nullptr, 8000000 + 0x4000 + 1, 0) == 0);  // nor a package of ID 1
    CHECK(test(list, nullptr, 8000000 + 0x5000, 0) == 0);      // past the magic range: the flag list's answer
    // Full vanilla list: a scratch slot instead of a NULL write.
    for (int i = 0; i < 0x130; i++) list[0x38 / 4 + 2 * i] = 1000 + i;
    int* d = slot(list, nullptr, 50);
    CHECK(d != nullptr && d[0] == 50);

    // Owned list (FUN_0050A500): stats object, list at +0xBDC.
    static int stats[0x2C60 / 4];
    memset(stats, 0xFF, sizeof stats);
    SlotFn owned = (SlotFn)0x0050A500;
    int* o1 = owned(stats, nullptr, 200);
    CHECK(o1 == stats + 0xBDC / 4 && *o1 == 200);
    int* last = owned(stats, nullptr, 2200);
    CHECK(last && (last < stats || last >= stats + sizeof stats / 4) && *last == 2200);
    int* o2 = owned(stats, nullptr, 700);
    CHECK(o2 && (o2 < stats || o2 >= stats + sizeof stats / 4) && *o2 == 700);

    // Take-a-ride setter (FUN_0050A170, no side effects): vanilla bit, extended bit, dropped.
    memset(stats, 0, sizeof stats);
    SetFn ride = (SetFn)0x0050A170;
    ride(stats, nullptr, 33);
    CHECK(stats[(0x558 >> 2) + 1] == 2);
    ride(stats, nullptr, 700);
    ride(stats, nullptr, 2200);
    ride(stats, nullptr, 2201);
    ride(stats, nullptr, 5000);
    int nonzero = 0;
    for (int i = 0; i < (int)(sizeof stats / 4); i++) nonzero += stats[i] != 0;
    CHECK(nonzero == 1);

    // Garage list loop bounds and sort-key table.
    CHECK(*(unsigned*)(0x006C587C + 2) == 2201 && *(unsigned*)(0x006C5A55 + 2) == 2201);
    CHECK(*(BYTE*)0x006C57FB == 0xBD);

    // Maker groups past 20 cars: FUN_006C5740 files cars (equal sort keys: in
    // order), vfunc 0x12C reads them back, vfunc 0x130 copies the count.
    {
        typedef void(__fastcall * AddFn)(void* garage, void*, int* group, int id);
        typedef int(__fastcall * CarFn)(void* garage, void*, int g, int i);
        typedef void(__fastcall * CopyFn)(void* garage, void*, int g, int* out);
        const unsigned count = 0x3728 + groups * 0x6C;
        static int garage[((count + 4 + 15) & ~15u) / 4];
        unsigned table = *(unsigned*)(0x006C54C2 + 2);   // relocated table offset
        CHECK(table == 0x3728 && *(unsigned*)(0x006C7D90 + 1) == sizeof garage);
        CHECK(*(unsigned*)(0x006C6983 + 2) == count && *(unsigned*)(0x006C7BE0 + 2) == count - table);
        int* g0 = (int*)((char*)garage + table);
        int* g1 = g0 + 0x6C / 4;
        strcpy_s((char*)g0 + 0x54, 16, "OFFLINE A");
        strcpy_s((char*)g1 + 0x54, 16, "OFFLINE B");
        AddFn add = (AddFn)0x006C5740;
        for (int id = 1; id <= 45; id++) add(garage, nullptr, id % 3 ? g0 : g1, id);
        CHECK(g0[20] == 30 && g1[20] == 15);
        CarFn car = *(CarFn*)0x00E18B1C;
        int ok = 0;
        for (int i = 0, id = 1; id <= 45; id++)
            if (id % 3) ok += car(garage, nullptr, 0, i++) == id;
        CHECK(ok == 30 && car(garage, nullptr, 1, 14) == 45);
        int copy[0x6C / 4];
        (*(CopyFn*)0x00E18B20)(garage, nullptr, 0, copy);
        CHECK(copy[20] == 30 && copy[0] == 1 && strcmp((char*)copy + 0x54, "OFFLINE A") == 0);
        for (int id = 153; id <= 2200; id++) add(garage, nullptr, g0, id);
        CHECK(g0[20] == 2078 && car(garage, nullptr, 0, 2077) == 2200);

        // Insert into the final slot, then exercise the full-table guard (FUN_006C7BB0).
        typedef void(__fastcall * InsertFn)(int* table, void*, int** result, int* pos, int* group);
        InsertFn insert = (InsertFn)0x006C7BB0;
        int* last = g0 + (groups - 1) * (0x6C / 4);
        int* result = nullptr;
        garage[count / 4] = groups - 1;
        insert(g0, nullptr, &result, last, g1);
        CHECK(result == last && garage[count / 4] == groups && car(garage, nullptr, groups - 1, 14) == 45);
        insert(g0, nullptr, &result, last, g0);
        CHECK(garage[count / 4] == groups && last[20] == 15);
    }

    // The maker menu's per-car check (call at 0x007111D1 to FUN_00710DA0) for car i of a
    // group: a car sold at a garage the profile has opened (item type 2, garage 2) is
    // available. Card texts exist for i < 20 only; past them the screen holds other
    // things (issue #181: an int where the text object was read, a crash).
    {
        typedef bool(__fastcall * CheckFn)(void* screen, void*, void* item, int i);
        CHECK(*(BYTE*)0x007111D1 == 0xE8);
        CheckFn check = (CheckFn)(0x007111D1 + 5 + *(int*)(0x007111D1 + 1));
        CHECK((unsigned)(size_t)check != 0x00710DA0);
        static unsigned char engine[0x400], profile[0x14C + 0xA10], item[0x100];
        static unsigned screen[0x318 / 4 + 64];
        *(unsigned**)(engine + 0x36C) = (unsigned*)profile;
        unsigned* opened = (unsigned*)(profile + 0x14C + 0x9B8);   // {garage, bits} x 10
        opened[0] = 2;
        opened[1] = 1;
        *(int*)(item + 0xA0) = 2;
        *(int*)(item + 0xEC) = 2;
        for (unsigned& v : screen) v = (unsigned)(size_t)&screen[0];   // objects whose "vtable" is no vtable
        for (int i = 0; i < 20; i++) screen[0x1C0 / 4 + i] = 0;          // no card texts: nothing to write
        void* saved = *(void**)0x00FE7228;
        *(void**)0x00FE7228 = engine;
        CHECK(check(screen, nullptr, item, 3));
        CHECK(check(screen, nullptr, item, 31));
        CHECK(check(screen, nullptr, item, 999));
        opened[1] = 0;   // garage 2 not opened: not available, wherever the car is
        CHECK(!check(screen, nullptr, item, 3) && !check(screen, nullptr, item, 31));
        *(void**)0x00FE7228 = saved;
    }

    // Spool item lists past 1100 (SSIC SPOL): load through the patched 0x0059B6D0 from a
    // fake reader whose entry 0 is the list, then find UIDs through 0x0059B5A0.
    {
        typedef void(__fastcall * LoadFn)(void* self, void*, void* reader, int index);
        typedef unsigned(__fastcall * FindFn)(void* self, void*, unsigned lo, unsigned hi);
        static unsigned reader[0x5618 / 4];
        static unsigned list[1 + 1500 * 2];
        static unsigned char provider[0x2600];
        list[0] = 1500;
        for (unsigned i = 0; i < 1500; i++) {
            list[1 + 2 * i] = 0x1000 + i;
            list[2 + 2 * i] = 0x2D00AA00;
        }
        reader[0x44CC / 4] = (unsigned)(size_t)list;   // payload pointer of entry 0
        reader[0x55FC / 4] = 1;
        LoadFn load = (LoadFn)0x0059B6D0;
        FindFn find = (FindFn)0x0059B5A0;
        load(provider, nullptr, reader, 0);
        CHECK(*(unsigned*)(provider + 0x2260) == 1100);                        // inline part as vanilla sees it
        CHECK(find(provider, nullptr, 0x1000 + 1400, 0x2D00AA00) == 1400);      // past 1100: the side list
        CHECK(find(provider, nullptr, 0x1000 + 7, 0x2D00AA00) == 7);
        CHECK(find(provider, nullptr, 0x9999, 0x2D00AA00) == 0xFFFF);
        list[0] = 50;                                                           // a short list again
        load(provider, nullptr, reader, 0);
        CHECK(*(unsigned*)(provider + 0x2260) == 50);
        CHECK(find(provider, nullptr, 0x1000 + 1400, 0x2D00AA00) == 0xFFFF);    // side list dropped
        CHECK(find(provider, nullptr, 0x1000 + 49, 0x2D00AA00) == 49);
    }

    // HUD: ctor hook, garage card emblem hooks (itemState, sprite3d draw, mesh2d draw & popup sites).
    CHECK(*(BYTE*)0x006C6855 == 0xE8 && *(BYTE*)0x007118A5 == 0xE8);
    CHECK(*(BYTE*)0x007118AA == 0x90 && *(BYTE*)0x007118AC == 0x90 && *(BYTE*)0x007118AD == 0x74);
    CHECK(*(BYTE*)0x00B41BC4 == 0xE8 && *(BYTE*)0x00B41BC9 == 0x90 && *(BYTE*)0x00B41BCB == 0x90);
    CHECK(*(BYTE*)0x00B35840 == 0xE8 && *(BYTE*)0x00B35845 == 0x90 && *(BYTE*)0x00B35847 == 0x90);
    CHECK(*(BYTE*)0x0070F31E == 0xE8 && *(int*)0x0070F31F != (int)(0x006CC930 - 0x0070F323));
    CHECK(*(BYTE*)0x0070F68E == 0xE8 && *(int*)0x0070F68F != (int)(0x006CC930 - 0x0070F693));
    CHECK(*(BYTE*)0x00710636 == 0xE8 && *(int*)0x00710637 != (int)(0x006CC930 - 0x0071063B));
    CHECK(*(BYTE*)0x0070D72A == 0xE8 && *(int*)0x0070D72B != (int)(0x00ADA7F0 - 0x0070D72F));
    CHECK(mod_hud_cards_selftest() == 0);
    // The text length check of FUN_007215E0: a lone slot code keeps its length,
    // other strings of bytes up to 0x20 are empty as vanilla.
    CHECK(*(BYTE*)0x007216BE == 0xE9 && *(BYTE*)0x0072487A == 0xE9);
    CHECK(text_len("\x01") == 2 && text_len("\x0F") == 2 && text_len("A") == 2 && text_len("AB") == 3);
    CHECK(text_len("\x10") == 2 && text_len("\x11") == 2);
    CHECK(text_len(" ") == 0 && text_len("\x12") == 0 && text_len("\x09") == 0 && text_len("\x0B") == 0);
    CHECK(text_len("\x01\x02") == 0);
    CHECK(text_key("\x01") == 2 && text_key("A") == 2 && text_key(" ") == 0 && text_key("\x0C") == 0);
    CHECK(text_len("") == 0);
    // The maker list's name and badge string sets (0x6C6AC8, 0x6C6AE2) go to two plugin functions.
    {
        unsigned name_set = 0x006C6AC8 + 5 + *(int*)0x006C6AC9, badge_set = 0x006C6AE2 + 5 + *(int*)0x006C6AE3;
        CHECK(name_set != 0x00ACE110 && badge_set != 0x00ACE110 && name_set != badge_set);
        typedef void(__fastcall * SetFn)(void*, void*, const char*, int);
        ((SetFn)name_set)(nullptr, nullptr, nullptr, 0);
        ((SetFn)badge_set)(nullptr, nullptr, nullptr, 0);
    }
    CHECK(mod_garage_lists_selftest() == 0);
    // Card browser keys: every world's menu gets its Right/Left wrapped (issue #574).
    CHECK(mod_garage_keys_selftest() == 0);
    lua_heap_test();
    CHECK(mod_lua_bootstrap_selftest(dsf_plugin_dir()) == 0);
    // Hands: the arms' pose call goes through the plugin; the IK on a synthetic arm.
    CHECK(*(BYTE*)0x005676FF == 0xE8 && *(int*)0x00567700 != (int)(0x008609C0 - 0x00567704));
    // The occupant (chase views, AI drivers): his pose task and its two skin builds.
    CHECK(*(BYTE*)0x005668D3 == 0xE8 && *(int*)0x005668D4 != (int)(0x005650A0 - 0x005668D8));
    CHECK(*(BYTE*)0x005652FB == 0xE8 && *(int*)0x005652FC != (int)(0x00BCA840 - 0x00565300));
    CHECK(*(BYTE*)0x00565910 == 0xE8 && *(int*)0x00565911 != (int)(0x00BCA840 - 0x00565915));
    CHECK(mod_hands_selftest() == 0);
    CHECK(mod_dash_selftest() == 0);
    // Car packages ([archive] packages): list, checks, injection, reads, SSLP/VSCT copies, the sites.
    CHECK(mod_archive_pkg_selftest(dsf_plugin_dir()) == 0);
    // Runtime localized strings ([locale]): UTF-8/escape parsing and ID:n hooks.
    CHECK(mod_locale_selftest(dsf_plugin_dir()) == 0);
    // Draw queue: the three pushes go through the plugin, the trap branch is gone, and a
    // full queue drops the entry (FUN_00BB5710's thiscall, through the patched site).
    {
        CHECK(memcmp((void*)0x00BB5A95, "\x90\x90\x90\x90\x90\x90", 6) == 0);
        CHECK(*(int*)0x00BB5BB6 == *(int*)0x00BB5B4D + (0x00BB5B51 - 0x00BB5BBA));
        CHECK(*(int*)0x00BB7302 == *(int*)0x00BB5B4D + (0x00BB5B51 - 0x00BB7306));
        typedef void(__fastcall * PushFn)(void* queue, void*, const unsigned* entry);
        PushFn push = (PushFn)(0x00BB5B51 + *(int*)0x00BB5B4D);
        CHECK((unsigned)(size_t)push != 0x00BB5710);
        static unsigned entries[3 * 8];
        struct { long count, capacity; void* block; unsigned* entries; } q = {0, 2, nullptr, entries};
        unsigned e[8] = {1, 2, 3, 4, 5, 6, 7, 8};
        long before = mod_render_dropped();
        for (int i = 0; i < 3; i++) { e[0] = 10 + i; push(&q, nullptr, e); }
        CHECK(q.count == 2 && entries[0] == 10 && entries[8] == 11 && entries[15] == 8 && entries[16] == 0);
        CHECK(mod_render_dropped() == before + 1);
    }
    // Submodel pending hash table (issue #542): drive Driver.exe's real ctor (0x00BBB7D0),
    // FindOrInsert (0x00BBBE40), Find (0x00BBBD50) and Remove (0x00BBBCA0) past the 15,000
    // inline node limit, including the exact crashing UIDs from both dumps (#15010 and #15145).
    {
        CHECK(*(BYTE*)0x00BBBE9B == 0xE8 && *(int*)0x00BBBE9C != (int)(0x008CCAA0 - 0x00BBBEA0));
        typedef void*(__fastcall * CtorFn)(void* mgr, void*);
        typedef void**(__fastcall * FindOrInsertFn)(void* hash, void*, const uint64_t* uid);
        typedef void*(__fastcall * FindFn)(void* hash, void*, void** out_node, const uint64_t* uid);
        typedef void*(__fastcall * RemoveFn)(void* hash, void*, void** out_next, void* node);
        static uint8_t mgr[0x66928];
        memset(mgr, 0xCC, sizeof mgr);
        ((CtorFn)0x00BBB7D0)(mgr, nullptr);
        uint8_t* hash = mgr + 0x30;
        FindOrInsertFn find_or_insert = (FindOrInsertFn)0x00BBBE40;
        FindFn find_node = (FindFn)0x00BBBD50;
        RemoveFn remove_node = (RemoveFn)0x00BBBCA0;
        const uint32_t total = 16000;
        auto uid_for = [](uint32_t i) -> uint64_t {
            if (i == 15010) return (0x2D574C44ULL << 32) | 0x03EC12F0ULL;
            if (i == 15145) return (0x2D574C44ULL << 32) | 0x03F61280ULL;
            return (0x2D574C44ULL << 32) | (0x04000000ULL + i * 16ULL);
        };
        uint32_t overflow_before = mod_render_submodel_overflow_allocs();
        for (uint32_t i = 0; i < total; i++) {
            uint64_t uid = uid_for(i);
            void** slot = find_or_insert(hash, nullptr, &uid);
            CHECK(slot != nullptr && *slot == nullptr);
            if (slot) *slot = (void*)(uintptr_t)(0x10000000u + i);
        }
        // Cursor parked at +0x57E50 (never overwrote buckets), 1000 overflow nodes allocated.
        CHECK(*(uint32_t*)(hash + 0x00) == (uint32_t)(uintptr_t)(hash + 0x57E50));
        CHECK(*(uint32_t*)(hash + 0x04) == 0);
        CHECK(*(uint32_t*)(hash + 0x08) == total);
        CHECK(mod_render_submodel_overflow_allocs() == overflow_before + (total - 15000));
        CHECK(mod_render_submodel_slabs() >= 1);
        // Existing keys (inline and overflow, plus the #542 crashing pair) resolve cleanly.
        bool all_found = true;
        for (uint32_t i = 0; i < total; i++) {
            uint64_t uid = uid_for(i);
            void* node = nullptr;
            find_node(hash, nullptr, &node, &uid);
            if (!node || *(void**)((uint8_t*)node + 0x10) != (void*)(uintptr_t)(0x10000000u + i)) {
                all_found = false;
                break;
            }
        }
        CHECK(all_found);
        // Duplicate FindOrInsert returns existing slot without allocating.
        {
            uint64_t u_in = uid_for(42), u_ov = uid_for(15145);
            void** s_in = find_or_insert(hash, nullptr, &u_in);
            void** s_ov = find_or_insert(hash, nullptr, &u_ov);
            CHECK(*s_in == (void*)(uintptr_t)(0x10000000u + 42));
            CHECK(*s_ov == (void*)(uintptr_t)(0x10000000u + 15145));
            CHECK(*(uint32_t*)(hash + 0x08) == total);
        }
        // Remove all 16,000 nodes through Driver.exe's real Remove (0x00BBBCA0).
        for (uint32_t i = 0; i < total; i++) {
            uint64_t uid = uid_for(i);
            void* node = nullptr;
            find_node(hash, nullptr, &node, &uid);
            CHECK(node != nullptr);
            if (node) {
                void* next = nullptr;
                remove_node(hash, nullptr, &next, node);
            }
        }
        CHECK(*(uint32_t*)(hash + 0x04) == total && *(uint32_t*)(hash + 0x08) == 0);
        CHECK(*(void**)(hash + 0x668E4) == nullptr);
        // Re-inserting 16,000 new UIDs reuses all 16,000 recycled nodes with zero new overflow allocs.
        uint32_t overflow_mid = mod_render_submodel_overflow_allocs();
        for (uint32_t i = 0; i < total; i++) {
            uint64_t uid = (0x55AA55AAULL << 32) | i;
            void** slot = find_or_insert(hash, nullptr, &uid);
            if (slot) *slot = (void*)(uintptr_t)(0x20000000u + i);
        }
        CHECK(*(uint32_t*)(hash + 0x04) == 0 && *(uint32_t*)(hash + 0x08) == total);
        CHECK(*(uint32_t*)(hash + 0x00) == (uint32_t)(uintptr_t)(hash + 0x57E50));
        CHECK(mod_render_submodel_overflow_allocs() == overflow_mid);
        {
            uint64_t u_last = (0x55AA55AAULL << 32) | (total - 1);
            void* node = nullptr;
            find_node(hash, nullptr, &node, &u_last);
            CHECK(node && *(void**)((uint8_t*)node + 0x10) == (void*)(uintptr_t)(0x20000000u + total - 1));
        }
        printf("render submodel table selftest: 16000 insert/find/remove/recycle ok\n");
    }
    // Global resource hash arena (issue #678): drive Driver.exe's real ctor (0x00BAEE50),
    // Acquire (0x00BAED90), Find (0x00BAEE00) and Remove (0x00BAEEA0) past the 45,000
    // inline node limit, verifying bump_cursor parks at +0x127AC0 without touching
    // deferred_ptrs (+0x127AC8), overflow slabs allocate cleanly, and all 50,000 nodes
    // recycle through free_head with zero extra slab allocations.
    {
        CHECK(render_resource_arena_stats().active);
        CHECK(*(BYTE*)0x00BAEDB2 == 0x51 && *(BYTE*)0x00BAEDB4 == 0xE8);
        CHECK(*(BYTE*)0x00BAEEF5 == 0x89 && *(BYTE*)0x00BAEEF7 == 0xE8);
        // 0x00BAEDB6 must differ from vanilla (8B 81 C4 7A 12 00) so DSF Enhanced stands down too.
        static const BYTE kVanillaResBump[6] = {0x8B, 0x81, 0xC4, 0x7A, 0x12, 0x00};
        CHECK(memcmp((void*)0x00BAEDB6, kVanillaResBump, sizeof kVanillaResBump) != 0);

        typedef void*(__fastcall * ResCtorFn)(void* hash, void*);
        typedef void*(__fastcall * ResAcquireFn)(void* hash, void*, uint32_t uid_lo, uint32_t uid_hi, const uint32_t* val3);
        typedef uint32_t*(__fastcall * ResFindFn)(void* hash, void*, uint32_t uid_lo, uint32_t uid_hi);
        typedef void(__fastcall * ResRemoveFn)(void* hash, void*, uint32_t uid_lo, uint32_t uid_hi);

        static uint8_t res_hash[0x127AC8 + 0x40];
        memset(res_hash, 0xCC, sizeof res_hash);
        // Canary immediately after bump_cursor (+0x127AC8 = deferred_ptrs[0..15]).
        for (uint32_t i = 0; i < 16; i++) *(uint32_t*)(res_hash + 0x127AC8 + i * 4) = 0xDEADBEEFu ^ i;

        ((ResCtorFn)0x00BAEE50)(res_hash, nullptr);
        CHECK(*(uint32_t*)(res_hash + 0x127AC0) == 0);
        CHECK(*(uint32_t*)(res_hash + 0x127AC4) == (uint32_t)(uintptr_t)(res_hash + 0x20000));

        ResAcquireFn acquire = (ResAcquireFn)0x00BAED90;
        ResFindFn find = (ResFindFn)0x00BAEE00;
        ResRemoveFn remove = (ResRemoveFn)0x00BAEEA0;
        const uint32_t total = 50000;
        ResourceArenaStats before = render_resource_arena_stats();

        for (uint32_t i = 0; i < total; i++) {
            uint32_t val[3] = {0x30000000u + i, 0x5445585Fu, 0};
            acquire(res_hash, nullptr, 0x10000000u + i * 7u, 0x5F544558u ^ (i >> 8), val);
        }
        // Cursor parked at +0x127AC0, free_head null, deferred_ptrs canary completely intact.
        CHECK(*(uint32_t*)(res_hash + 0x127AC0) == 0);
        CHECK(*(uint32_t*)(res_hash + 0x127AC4) == (uint32_t)(uintptr_t)(res_hash + 0x127AC0));
        bool canary_ok = true;
        for (uint32_t i = 0; i < 16; i++)
            canary_ok &= *(uint32_t*)(res_hash + 0x127AC8 + i * 4) == (0xDEADBEEFu ^ i);
        CHECK(canary_ok);

        ResourceArenaStats after_ins = render_resource_arena_stats();
        CHECK(after_ins.overflow_issued == before.overflow_issued + (total - 45000));
        CHECK(after_ins.overflow_slabs == before.overflow_slabs + 2);
        CHECK(after_ins.live == before.live + total);
        CHECK(after_ins.live_peak >= total);

        bool all_found = true;
        for (uint32_t i = 0; i < total; i++) {
            uint32_t* slot = find(res_hash, nullptr, 0x10000000u + i * 7u, 0x5F544558u ^ (i >> 8));
            if (!slot || slot[0] != 0x30000000u + i || slot[1] != 0x5445585Fu || slot[2] != 0) {
                all_found = false;
                break;
            }
        }
        CHECK(all_found);

        // Removing an absent key must not touch free list or counters.
        remove(res_hash, nullptr, 0x99999999u, 0x11111111u);
        CHECK(render_resource_arena_stats().frees == after_ins.frees);

        // Remove all 50,000 nodes through Driver.exe's real Remove (0x00BAEEA0).
        for (uint32_t i = 0; i < total; i++)
            remove(res_hash, nullptr, 0x10000000u + i * 7u, 0x5F544558u ^ (i >> 8));
        ResourceArenaStats after_rem = render_resource_arena_stats();
        CHECK(after_rem.live == before.live);
        CHECK(after_rem.free_count == before.free_count + total);
        CHECK(after_rem.frees == after_ins.frees + total);
        CHECK(*(uint32_t*)(res_hash + 0x127AC0) != 0);
        CHECK(find(res_hash, nullptr, 0x10000000u, 0x5F544558u) == nullptr);
        CHECK(find(res_hash, nullptr, 0x10000000u + 45000u * 7u, 0x5F544558u ^ (45000u >> 8)) == nullptr);

        // Re-inserting 50,000 new keys must reuse all 50,000 recycled nodes with zero new overflow allocs.
        for (uint32_t i = 0; i < total; i++) {
            uint32_t val[3] = {0x40000000u + i, 0x5F545256u, 0};
            acquire(res_hash, nullptr, 0x20000000u + i * 11u, 0xAA55AA55u ^ (i >> 7), val);
        }
        ResourceArenaStats after_rec = render_resource_arena_stats();
        CHECK(after_rec.overflow_issued == after_ins.overflow_issued);
        CHECK(after_rec.overflow_slabs == after_ins.overflow_slabs);
        CHECK(after_rec.recycled_pops == after_rem.recycled_pops + total);
        CHECK(after_rec.free_count == before.free_count);
        CHECK(after_rec.live == before.live + total);
        CHECK(*(uint32_t*)(res_hash + 0x127AC0) == 0);
        CHECK(*(uint32_t*)(res_hash + 0x127AC4) == (uint32_t)(uintptr_t)(res_hash + 0x127AC0));
        uint32_t* last_slot = find(res_hash, nullptr, 0x20000000u + (total - 1) * 11u, 0xAA55AA55u ^ ((total - 1) >> 7));
        CHECK(last_slot && last_slot[0] == 0x40000000u + (total - 1) && last_slot[1] == 0x5F545256u);
        printf("render resource hash arena selftest: 50000 insert/find/remove/recycle ok\n");
    }
    CHECK(mod_traffic_selftest() == 0);
    CHECK(mod_rear_hubs_selftest() == 0);
    CHECK(mod_popup_lamps_selftest() == 0);
    CHECK(mod_headlights_selftest() == 0);
    printf("%s (%d failures); log: %s\\dsfcars.log\n", failures ? "FAILED" : "ok", failures, dsf_plugin_dir());
    return failures ? 1 : 0;
}
