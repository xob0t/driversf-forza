// Lua heap and built-in user-script bootstrapper.
// See research/asi.md ("Lua heap", "Lua bootstrapper") and research/in-game-tests.md.
//
// Part 1 — Lua heap:
// Vanilla (Driver.exe 1.04, confirmed-static): FUN_005E4BF0 creates heap 3 of
// the engine's heap manager ([0x012536AC]) as one 10 MB block (push 0xA00000
// at 0x005E4C05; FUN_0075A190 -> FUN_00758EE0 mallocs it once, it never
// grows). The Lua state is made by lua_newstate(FUN_005E4AB0, 0) at
// 0x005E7DBC; FUN_005E4AB0, the lua_Alloc, allocates, reallocates and frees in
// that block and returns NULL ("Lua heap out of memory") when it is full. Lua
// 5.1 turns that into a "not enough memory" error at whatever allocation hit
// it: inside the VM, inside the collector, inside game C++ code between two
// API calls. The game's pcall wrapper (FUN_005E4760) drops the error, so
// nothing is logged and the state is left half-updated.
//
// This module:
//   1. makes the block bigger (`[lua] arena_mb`, default 32), so the game's own
//      allocator keeps serving every request of a large roster;
//   2. puts its own lua_Alloc in the lua_newstate call: blocks come from the
//      game's arena while it has room, and a request the arena can't serve
//      comes from a private Win32 heap instead (`overflow=1`), so there is no
//      fixed limit at all. Frees and reallocs go to whichever heap owns the
//      pointer (the arena is one address range).
//
// Part 2 — Built-in Lua bootstrapper (`[lua] bootstrap=1`):
// Vanilla Lua VM init calls OpenScriptLoader(L) at 0x005E7E04 (E8 07 2A 07 00
// -> 0x0065A810), right after luaL_openlibs, engine libs and MediaPath="COM:",
// and right before COM:luaScripts\loadFiles.lua.
// Hooking that call site lets dsfcars.asi register a print() logger to
// <game>\Driver.log (`lua_log=1`, `log_file=Driver.log`) and bootstrap
// Common\UserLuaScripts\bootstrap.lua when configuration\configselector.lua's
// launchScripts() runs, without requiring DriverNGHook.asi or the VC++ x86
// redistributable. If DriverNGHook.asi is loaded (at init or runtime) or
// 0x005E7E04 is already patched, the bootstrapper stands down cleanly.
#include "game_addrs.h"
#include "patch.h"

#define WIN32_LEAN_AND_MEAN
#include <windows.h>

#include <stdio.h>
#include <string.h>

typedef void*(__cdecl* LuaAlloc)(void* ud, void* ptr, size_t osize, size_t nsize);

static const uint32_t kVanillaAlloc = 0x005E4AB0;     // the game's lua_Alloc (heap 3)
static const uint32_t kNewStatePush = 0x005E7DB7;   // push 0x005E4AB0 before call lua_newstate (0x005F4E40)
static const uint8_t kNewStatePushBytes[5] = {0x68, 0xB0, 0x4A, 0x5E, 0x00};
static const uint32_t kArenaSizePush = 0x005E4C05;  // push 0xA00000: heap 3's size, in FUN_005E4BF0
static const uint8_t kArenaSizePushBytes[5] = {0x68, 0x00, 0x00, 0xA0, 0x00};
static const uint32_t kHeapManager = 0x012536AC;    // heap manager: heap pointers by index
static const int kLuaHeap = 3;

// Confirmed-static Driver.exe 1.04 Lua 5.1.2 C-API addresses (see _ref/DriverNGToolkit/DriverLuaShim/DriverLuaShim.c).
static const uint32_t kOpenScriptLoaderCall = 0x005E7E04;
static const uint8_t kOpenScriptLoaderCallBytes[5] = {0xE8, 0x07, 0x2A, 0x07, 0x00};
static const uint32_t kOpenScriptLoader = 0x0065A810;     // void __cdecl (lua_State*)
static const uint32_t kLuaDProtectedParser = 0x00607730;  // int __cdecl (lua_State*, LuaZIO*, const char*)
static const uint32_t kLuaPCall = 0x005F1CA0;             // int __cdecl (lua_State*, int, int, int)
static const uint32_t kLuaToLString = 0x005F2D20;         // const char* __cdecl (lua_State*, int, size_t*)
static const uint32_t kLuaSetTop = 0x005E9310;            // void __cdecl (lua_State*, int)
static const uint32_t kLuaGetTop = 0x005E9300;            // int __cdecl (lua_State*)
static const uint32_t kLuaPushCClosure = 0x00601540;      // void __cdecl (lua_State*, LuaCFunction, int)
static const uint32_t kLuaSetField = 0x005EF6D0;          // void __cdecl (lua_State*, int, const char*)
static const uint32_t kLuaGetField = 0x005EF640;          // void __cdecl (lua_State*, int, const char*)
static const uint32_t kLuaPushValue = 0x005E93E0;         // void __cdecl (lua_State*, int)
static const int kLuaGlobalsIndex = -10002;               // 0xFFFFD8EE (confirmed at 0x005E7DF3)

typedef const char*(__cdecl* LuaReaderFn)(void* L, void* ud, size_t* sz);
typedef int(__cdecl* LuaCFunction)(void* L);
typedef void(__cdecl* OpenScriptLoaderFn)(void* L);
typedef int(__cdecl* LuaDProtectedParserFn)(void* L, void* z, const char* name);
typedef int(__cdecl* LuaPCallFn)(void* L, int nargs, int nresults, int errfunc);
typedef const char*(__cdecl* LuaToLStringFn)(void* L, int idx, size_t* len);
typedef void(__cdecl* LuaSetTopFn)(void* L, int idx);
typedef int(__cdecl* LuaGetTopFn)(void* L);
typedef void(__cdecl* LuaPushCClosureFn)(void* L, LuaCFunction fn, int n);
typedef void(__cdecl* LuaSetFieldFn)(void* L, int idx, const char* k);
typedef void(__cdecl* LuaGetFieldFn)(void* L, int idx, const char* k);
typedef void(__cdecl* LuaPushValueFn)(void* L, int idx);

// Lua 5.1.2 ZIO struct (_ref/DriverNGToolkit/src_dependency/lua/src/lzio.h:56).
struct LuaZIO {
    size_t n;            // bytes still unread
    const char* p;       // current position in buffer
    LuaReaderFn reader;  // reader callback
    void* data;          // reader userdata
    void* L;             // lua_State*
};
static_assert(sizeof(LuaZIO) == 20, "Lua 5.1 ZIO must be 20 bytes on x86");

struct LuaLoadBuf {
    const char* s;
    size_t size;
};

static HANDLE g_heap = nullptr;    // overflow heap (null: overflow=0)
static long g_fails = 0;           // requests the arena refused
static size_t g_over_bytes = 0;    // bytes in the overflow heap now
static uint32_t g_over_mark = 0;   // overflow use logged at each new 256 KB
static uint32_t g_total_mark = 0;  // Lua's own byte count logged at each new MB

static CRITICAL_SECTION g_lua_log_lock;
static bool g_lua_log_lock_ready = false;
static bool g_lua_log_enabled = false;
static bool g_lua_log_truncated = false;
static char g_lua_log_path[MAX_PATH] = {};
static long g_lua_state_count = 0;
static bool g_runtime_standdown_logged = false;

// ---- Lua heap ------------------------------------------------------------

// The arena: one block from FUN_00758EE0 with its header at the start (+4 = size).
static uint8_t* arena(uint32_t* size)
{
    uint8_t** heaps = *(uint8_t***)kHeapManager;
    uint8_t* a = heaps ? heaps[kLuaHeap] : nullptr;
    *size = a ? *(uint32_t*)(a + 4) : 0;
    return a;
}

static bool in_arena(const void* p)
{
    uint32_t size;
    uint8_t* a = arena(&size);
    return a && (const uint8_t*)p >= a && (const uint8_t*)p < a + size;
}

static uint32_t lua_total_bytes()
{
    uint8_t* L = *(uint8_t**)dsf_addr::kLuaState;
    uint8_t* g = L ? *(uint8_t**)(L + 0x10) : nullptr;   // L->l_G
    return g ? *(uint32_t*)(g + 0x44) : 0;               // g->totalbytes
}

static void note_over(size_t before)
{
    if (g_over_bytes > before && (g_over_bytes >> 18) > g_over_mark) {
        g_over_mark = (uint32_t)(g_over_bytes >> 18);
        dsf_log("lua: overflow heap holds %u KB, Lua %u KB", (unsigned)(g_over_bytes >> 10), lua_total_bytes() >> 10);
    }
}

static void* __cdecl lua_alloc(void* ud, void* ptr, size_t osize, size_t nsize)
{
    LuaAlloc vanilla = (LuaAlloc)kVanillaAlloc;
    if (ptr && g_heap && !in_arena(ptr)) {   // an overflow block
        size_t before = g_over_bytes;
        g_over_bytes -= HeapSize(g_heap, 0, ptr);
        if (nsize == 0) {
            HeapFree(g_heap, 0, ptr);
            return nullptr;
        }
        void* p = HeapReAlloc(g_heap, 0, ptr, nsize);
        g_over_bytes += HeapSize(g_heap, 0, p ? p : ptr);
        note_over(before);
        return p;
    }
    void* p = vanilla(ud, ptr, osize, nsize);
    if (p || nsize == 0) {
        uint32_t mb = lua_total_bytes() >> 20;
        if (mb > g_total_mark) {
            g_total_mark = mb;
            uint32_t size;
            arena(&size);
            dsf_log("lua: Lua heap passed %u MB (arena %u MB)", mb, size >> 20);
        }
        return p;
    }
    long n = InterlockedIncrement(&g_fails);
    if (n <= 4 || (n & (n - 1)) == 0)
        dsf_log("lua: arena full: request of %u bytes (block of %u) refused, Lua holds %u KB; %s (failure %ld)",
                (unsigned)nsize, (unsigned)osize, lua_total_bytes() >> 10,
                g_heap ? "served from the overflow heap" : "Lua gets NULL (overflow=0)", n);
    if (!g_heap) return nullptr;
    p = HeapAlloc(g_heap, 0, nsize);
    if (!p) return nullptr;
    size_t before = g_over_bytes;
    g_over_bytes += HeapSize(g_heap, 0, p);
    note_over(before);
    if (ptr) {   // an arena block that couldn't grow: move it out (it stays where it was if this fails)
        memcpy(p, ptr, osize < nsize ? osize : nsize);
        vanilla(ud, ptr, osize, 0);
    }
    return p;
}

static void init_lua_heap()
{
    uint32_t size;
    if (*(void**)dsf_addr::kLuaState || arena(&size)) {
        dsf_log("lua: the Lua state or its heap exists already; Lua heap left alone");
        return;
    }
    int mb = cfg_int("lua", "arena_mb", 32);
    if (mb > 10 && mb <= 512) {
        uint8_t push[5] = {0x68};
        uint32_t bytes = (uint32_t)mb << 20;
        memcpy(push + 1, &bytes, 4);
        if (patch_bytes(kArenaSizePush, push, sizeof push, kArenaSizePushBytes))
            dsf_log("lua: Lua arena %d MB (vanilla 10)", mb);
        else
            dsf_log("lua: arena size push at %08X differs; arena stays as it is", kArenaSizePush);
    }
    if (!cfg_bool("lua", "overflow", true)) {
        dsf_log("lua: overflow=0: a full arena fails requests as vanilla (logged)");
    } else if (!(g_heap = HeapCreate(0, 0, 0))) {
        dsf_log("lua: HeapCreate failed (%lu); no overflow heap", GetLastError());
    }
    uint8_t push[5] = {0x68};
    uint32_t target = (uint32_t)(void*)lua_alloc;
    memcpy(push + 1, &target, 4);
    if (!patch_bytes(kNewStatePush, push, sizeof push, kNewStatePushBytes)) {
        dsf_log("lua: lua_newstate's allocator push at %08X differs; no overflow, no heap log", kNewStatePush);
        return;
    }
    dsf_log("lua: lua_Alloc patched at %08X; a full arena %s", kNewStatePush,
            g_heap ? "overflows into a private heap" : "fails requests (logged)");
}

// ---- Built-in Lua bootstrapper & print logger ----------------------------

static void resolve_lua_log_path(const char* name, char* out, size_t out_size)
{
    out[0] = 0;
    if (!name || !name[0]) return;
    // Absolute path ("X:\..." or "\\...") is used as-is; otherwise resolve relative to the exe folder.
    bool absolute = (name[0] == '\\' || name[0] == '/') || (name[1] == ':');
    if (absolute) {
        _snprintf_s(out, out_size, _TRUNCATE, "%s", name);
        return;
    }
    char exe_dir[MAX_PATH] = {};
    DWORD n = GetModuleFileNameA(nullptr, exe_dir, MAX_PATH);
    if (n == 0 || n >= MAX_PATH) return;
    char* slash = strrchr(exe_dir, '\\');
    if (slash) *slash = 0;
    _snprintf_s(out, out_size, _TRUNCATE, "%s\\%s", exe_dir, name);
}

static void lua_log_truncate_locked()
{
    if (g_lua_log_truncated || !g_lua_log_enabled || !g_lua_log_path[0]) return;
    HANDLE h = CreateFileA(g_lua_log_path, GENERIC_WRITE,
                           FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                           nullptr, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h != INVALID_HANDLE_VALUE) CloseHandle(h);
    g_lua_log_truncated = true;
}

static void lua_log_write_line(const char* prefix, const char* msg, size_t msg_len)
{
    if (!g_lua_log_enabled || !g_lua_log_path[0] || !g_lua_log_lock_ready) return;
    size_t pref_len = prefix ? strlen(prefix) : 0;
    EnterCriticalSection(&g_lua_log_lock);
    lua_log_truncate_locked();
    HANDLE h = CreateFileA(g_lua_log_path, FILE_APPEND_DATA,
                           FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                           nullptr, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h != INVALID_HANDLE_VALUE) {
        DWORD written = 0;
        char stack_buf[4096];
        if (pref_len + msg_len + 2 <= sizeof stack_buf) {
            if (pref_len) memcpy(stack_buf, prefix, pref_len);
            if (msg_len) memcpy(stack_buf + pref_len, msg, msg_len);
            stack_buf[pref_len + msg_len] = '\r';
            stack_buf[pref_len + msg_len + 1] = '\n';
            WriteFile(h, stack_buf, (DWORD)(pref_len + msg_len + 2), &written, nullptr);
        } else {
            if (pref_len) WriteFile(h, prefix, (DWORD)pref_len, &written, nullptr);
            if (msg_len) WriteFile(h, msg, (DWORD)msg_len, &written, nullptr);
            WriteFile(h, "\r\n", 2, &written, nullptr);
        }
        CloseHandle(h);
    }
    LeaveCriticalSection(&g_lua_log_lock);
}

static const char* __cdecl lua_buf_reader(void*, void* ud, size_t* sz)
{
    LuaLoadBuf* lb = (LuaLoadBuf*)ud;
    if (lb->size == 0) return nullptr;
    *sz = lb->size;
    lb->size = 0;
    return lb->s;
}

static int lua_load_buffer(void* L, const char* src, size_t len, const char* chunk_name)
{
    LuaLoadBuf lb = {src, len};
    LuaZIO z = {0, nullptr, lua_buf_reader, &lb, L};
    return ((LuaDProtectedParserFn)kLuaDProtectedParser)(L, &z, chunk_name ? chunk_name : "?");
}

struct LineBuf {
    char stack[4096];
    char* data;
    size_t len;
    size_t cap;
    bool heap;

    void init()
    {
        data = stack;
        len = 0;
        cap = sizeof stack;
        heap = false;
    }

    void append(const char* s, size_t n)
    {
        static const size_t kMaxLine = 256u * 1024u;
        if (n == 0 || len >= kMaxLine) return;
        if (n > kMaxLine - len) n = kMaxLine - len;
        if (len + n > cap) {
            size_t new_cap = cap * 2;
            while (new_cap < len + n) new_cap *= 2;
            if (new_cap > kMaxLine) new_cap = kMaxLine;
            char* p = (char*)(heap ? HeapReAlloc(GetProcessHeap(), 0, data, new_cap)
                                   : HeapAlloc(GetProcessHeap(), 0, new_cap));
            if (!p) return;
            if (!heap && len) memcpy(p, data, len);
            data = p;
            cap = new_cap;
            heap = true;
        }
        memcpy(data + len, s, n);
        len += n;
    }

    void free_if_heap()
    {
        if (heap && data) HeapFree(GetProcessHeap(), 0, data);
        data = nullptr;
        heap = false;
    }
};

static int __cdecl lua_print_fn(void* L)
{
    LuaGetTopFn fn_gettop = (LuaGetTopFn)kLuaGetTop;
    LuaSetTopFn fn_settop = (LuaSetTopFn)kLuaSetTop;
    LuaGetFieldFn fn_getfield = (LuaGetFieldFn)kLuaGetField;
    LuaPushValueFn fn_pushvalue = (LuaPushValueFn)kLuaPushValue;
    LuaPCallFn fn_pcall = (LuaPCallFn)kLuaPCall;
    LuaToLStringFn fn_tolstring = (LuaToLStringFn)kLuaToLString;

    int n = fn_gettop(L);
    fn_getfield(L, kLuaGlobalsIndex, "tostring");  // stack[n + 1] = tostring
    LineBuf buf;
    buf.init();
    for (int i = 1; i <= n; i++) {
        fn_pushvalue(L, n + 1);
        fn_pushvalue(L, i);
        const char* s = nullptr;
        size_t slen = 0;
        if (fn_pcall(L, 1, 1, 0) == 0) {
            s = fn_tolstring(L, -1, &slen);
            if (!s) {
                s = "(null)";
                slen = 6;
            }
        } else {
            s = "(tostring error)";
            slen = 16;
        }
        if (i > 1) buf.append("\t", 1);
        buf.append(s, slen);
        fn_settop(L, n + 1);  // pop result or error
    }
    fn_settop(L, n);  // pop tostring
    lua_log_write_line("[Lua] ", buf.data, buf.len);
    buf.free_if_heap();
    return 0;
}

static int __cdecl lua_bootstrap_status_fn(void* L)
{
    LuaToLStringFn fn_tolstring = (LuaToLStringFn)kLuaToLString;
    size_t len = 0;
    const char* msg = fn_tolstring(L, 1, &len);
    if (!msg) {
        msg = "";
        len = 0;
    }
    dsf_log("lua: bootstrap: %.*s", (int)len, msg);
    lua_log_write_line("[Lua] [dsfcars] ", msg, len);
    return 0;
}

// Embedded Lua bootstrapper run right after OpenScriptLoader(L) (before loadFiles.lua).
// Matches DriverNGHook's UserLuaMediaPath / user_fileExists / user_open / launchScripts contract
// (see _ref/DriverNGToolkit/data/scripts/game_autoexec.lua and tools/game/lua/player/bootstrap.lua).
// Receives lua_bootstrap_status_fn as its single chunk argument (`...`).
static const char kBootstrapLua[] =
    "local dsf_status = ...\n"
    "UserLuaMediaPath = MediaPath .. \"UserLuaScripts\\\\\"\n"
    "function user_fileExists(filename)\n"
    "  if type(filename) ~= \"string\" then return false end\n"
    "  local f = io.open(UserLuaMediaPath .. filename, \"r\")\n"
    "  if f ~= nil then\n"
    "    io.close(f)\n"
    "    return true\n"
    "  end\n"
    "  return false\n"
    "end\n"
    "local function _user_open(filename)\n"
    "  if type(filename) ~= \"string\" then\n"
    "    return false, \"user_open: filename must be a string\"\n"
    "  end\n"
    "  local full = UserLuaMediaPath .. filename\n"
    "  print(\"[NOTE] loading user file '\" .. filename .. \"'\")\n"
    "  local depth = (rawget(_G, \"dsfcarsGcDepth\") or 0) + 1\n"
    "  rawset(_G, \"dsfcarsGcDepth\", depth)\n"
    "  if depth == 1 then collectgarbage(\"stop\") end\n"
    "  local called, a, b = pcall(ScriptLoader.ri_dofilefromdisk, full)\n"
    "  depth = (rawget(_G, \"dsfcarsGcDepth\") or 1) - 1\n"
    "  rawset(_G, \"dsfcarsGcDepth\", depth)\n"
    "  if depth <= 0 then\n"
    "    rawset(_G, \"dsfcarsGcDepth\", 0)\n"
    "    collectgarbage(\"restart\")\n"
    "  end\n"
    "  if not called then\n"
    "    print(\"\\t\" .. tostring(a))\n"
    "    return false, a\n"
    "  end\n"
    "  if type(b) == \"table\" then\n"
    "    return true, b\n"
    "  elseif type(b) == \"function\" then\n"
    "    local fok, ferr = pcall(b)\n"
    "    if not fok then\n"
    "      print(\"\\t\" .. tostring(ferr))\n"
    "      return false, ferr\n"
    "    end\n"
    "    return true, nil\n"
    "  elseif type(b) == \"string\" then\n"
    "    if b == full then\n"
    "      return true, nil\n"
    "    end\n"
    "    print(\"\\t\" .. b)\n"
    "    return false, b\n"
    "  elseif b == nil then\n"
    "    if a ~= nil and a ~= full then\n"
    "      print(\"\\t\" .. tostring(a))\n"
    "    end\n"
    "    return false, a\n"
    "  else\n"
    "    return true, b\n"
    "  end\n"
    "end\n"
    "local _launchScripts = nil\n"
    "local _bootstrapper = nil\n"
    "local function _hookLaunchScripts(...)\n"
    "  if _bootstrapper == nil then\n"
    "    if user_fileExists(\"bootstrap.lua\") then\n"
    "      local ok, bs = user_open(\"bootstrap.lua\")\n"
    "      if ok and type(bs) == \"table\" then\n"
    "        _bootstrapper = bs\n"
    "        if type(bs.Init) == \"function\" then\n"
    "          local iok, ierr = pcall(bs.Init)\n"
    "          if not iok then\n"
    "            dsf_status(\"bootstrap.lua Init failed: \" .. tostring(ierr))\n"
    "          end\n"
    "        end\n"
    "      else\n"
    "        dsf_status(\"bootstrap.lua failed to load: \" .. tostring(bs))\n"
    "      end\n"
    "    else\n"
    "      dsf_status(\"Common\\\\UserLuaScripts\\\\bootstrap.lua not found\")\n"
    "    end\n"
    "  end\n"
    "  if _bootstrapper ~= nil and type(_bootstrapper.Launch) == \"function\" then\n"
    "    local lok, lerr = pcall(_bootstrapper.Launch)\n"
    "    if not lok then\n"
    "      dsf_status(\"bootstrap.lua Launch failed: \" .. tostring(lerr))\n"
    "    else\n"
    "      dsf_status(\"bootstrap.lua launched\")\n"
    "    end\n"
    "  end\n"
    "  if type(_launchScripts) == \"function\" then\n"
    "    return _launchScripts(...)\n"
    "  end\n"
    "end\n"
    "local ReadOnly = {\n"
    "  user_open = _user_open,\n"
    "  launchScripts = _hookLaunchScripts,\n"
    "}\n"
    "local function _newindex(tab, name, value)\n"
    "  if name == \"launchScripts\" then\n"
    "    _launchScripts = value\n"
    "    return\n"
    "  end\n"
    "  if rawget(ReadOnly, name) ~= nil then\n"
    "    return\n"
    "  end\n"
    "  rawset(tab, name, value)\n"
    "end\n"
    "setmetatable(_G, { __index = ReadOnly, __newindex = _newindex })\n"
    "dsf_status(\"Lua bootstrapper ready (waiting for launchScripts)\")\n";

static void __cdecl open_script_loader_hook(void* L)
{
    ((OpenScriptLoaderFn)kOpenScriptLoader)(L);

    // Reverse load-order safety: if DriverNGHook.asi loaded after dsfcars.asi, stand down cleanly.
    if (GetModuleHandleA("DriverNGHook.asi") != nullptr) {
        if (!g_runtime_standdown_logged) {
            g_runtime_standdown_logged = true;
            dsf_log("lua: bootstrap: DriverNGHook.asi loaded at runtime; standing down");
        }
        return;
    }

    if (!L) return;

    LuaGetTopFn fn_gettop = (LuaGetTopFn)kLuaGetTop;
    LuaSetTopFn fn_settop = (LuaSetTopFn)kLuaSetTop;
    LuaPushCClosureFn fn_pushcclosure = (LuaPushCClosureFn)kLuaPushCClosure;
    LuaSetFieldFn fn_setfield = (LuaSetFieldFn)kLuaSetField;
    LuaPCallFn fn_pcall = (LuaPCallFn)kLuaPCall;
    LuaToLStringFn fn_tolstring = (LuaToLStringFn)kLuaToLString;

    long state_num = InterlockedIncrement(&g_lua_state_count);
    dsf_log("lua: bootstrap: OpenScriptLoader state #%ld (%p)", state_num, L);

    // Truncate Driver.log once per process startup (never before confirming DriverNGHook is absent).
    if (g_lua_log_enabled && g_lua_log_lock_ready) {
        EnterCriticalSection(&g_lua_log_lock);
        lua_log_truncate_locked();
        LeaveCriticalSection(&g_lua_log_lock);
    }

    int saved_top = fn_gettop(L);

    if (g_lua_log_enabled) {
        fn_pushcclosure(L, lua_print_fn, 0);
        fn_setfield(L, kLuaGlobalsIndex, "print");
    }

    int load_status = lua_load_buffer(L, kBootstrapLua, sizeof(kBootstrapLua) - 1, "=dsfcars_bootstrap");
    if (load_status != 0) {
        size_t elen = 0;
        const char* err = fn_tolstring(L, -1, &elen);
        if (!err) {
            err = "(unknown parse error)";
            elen = 21;
        }
        dsf_log("lua: bootstrap: parse error (%d): %.*s", load_status, (int)elen, err);
        lua_log_write_line("[Lua] [dsfcars] bootstrap parse error: ", err, elen);
        fn_settop(L, saved_top);
        return;
    }

    fn_pushcclosure(L, lua_bootstrap_status_fn, 0);
    int call_status = fn_pcall(L, 1, 0, 0);
    if (call_status != 0) {
        size_t elen = 0;
        const char* err = fn_tolstring(L, -1, &elen);
        if (!err) {
            err = "(unknown runtime error)";
            elen = 23;
        }
        dsf_log("lua: bootstrap: runtime error (%d): %.*s", call_status, (int)elen, err);
        lua_log_write_line("[Lua] [dsfcars] bootstrap runtime error: ", err, elen);
    }

    fn_settop(L, saved_top);
}

static void init_lua_bootstrap()
{
    if (!cfg_bool("lua", "bootstrap", true)) {
        dsf_log("lua: bootstrap=0: built-in Lua bootstrapper disabled in ini");
        return;
    }
    if (GetModuleHandleA("DriverNGHook.asi") != nullptr) {
        dsf_log("lua: bootstrap: DriverNGHook.asi is already loaded; standing down");
        return;
    }
    if (!bytes_equal(kOpenScriptLoaderCall, kOpenScriptLoaderCallBytes, sizeof kOpenScriptLoaderCallBytes)) {
        check_bytes(kOpenScriptLoaderCall, kOpenScriptLoaderCallBytes, sizeof kOpenScriptLoaderCallBytes);
        dsf_log("lua: bootstrap: OpenScriptLoader call at %08X already patched (another hook?); standing down",
                kOpenScriptLoaderCall);
        return;
    }

    if (!g_lua_log_lock_ready) {
        InitializeCriticalSection(&g_lua_log_lock);
        g_lua_log_lock_ready = true;
    }
    g_lua_log_enabled = cfg_bool("lua", "lua_log", true);
    if (g_lua_log_enabled) {
        char log_name[MAX_PATH] = {};
        cfg_str("lua", "log_file", "Driver.log", log_name, sizeof log_name);
        resolve_lua_log_path(log_name, g_lua_log_path, sizeof g_lua_log_path);
        if (!g_lua_log_path[0]) g_lua_log_enabled = false;
    }

    if (!patch_call(kOpenScriptLoaderCall, (void*)open_script_loader_hook, kOpenScriptLoaderCallBytes)) {
        dsf_log("lua: bootstrap: patching %08X failed; standing down", kOpenScriptLoaderCall);
        return;
    }
    dsf_log("lua: bootstrap: hooked OpenScriptLoader at %08X (lua_log=%d%s%s)", kOpenScriptLoaderCall,
            g_lua_log_enabled ? 1 : 0, g_lua_log_enabled ? ", log=" : "", g_lua_log_enabled ? g_lua_log_path : "");
}

void mod_lua_init()
{
    init_lua_heap();
    init_lua_bootstrap();
}

#ifdef DSF_OFFLINE_TEST
int mod_lua_bootstrap_selftest(const char* dir)
{
    int fails = 0;
    // Verify 0x005E7E04 is patched to open_script_loader_hook.
    if (*(const uint8_t*)kOpenScriptLoaderCall != 0xE8) fails++;
    uint32_t target = kOpenScriptLoaderCall + 5 + *(const int32_t*)(kOpenScriptLoaderCall + 1);
    if (target != (uint32_t)(void*)open_script_loader_hook) fails++;

    // Verify lua_log_write_line creates, truncates once, and appends cleanly to a temp file.
    char saved_path[MAX_PATH];
    memcpy(saved_path, g_lua_log_path, sizeof saved_path);
    bool saved_enabled = g_lua_log_enabled;
    bool saved_trunc = g_lua_log_truncated;

    _snprintf_s(g_lua_log_path, sizeof g_lua_log_path, _TRUNCATE, "%s\\_lua_log_selftest.tmp", dir);
    g_lua_log_enabled = true;
    g_lua_log_truncated = false;

    lua_log_write_line("[Lua] ", "line1", 5);
    lua_log_write_line("[Lua] ", "a\tb", 3);

    HANDLE h = CreateFileA(g_lua_log_path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr, OPEN_EXISTING, 0,
                           nullptr);
    if (h == INVALID_HANDLE_VALUE) {
        fails++;
    } else {
        char buf[128] = {};
        DWORD got = 0;
        ReadFile(h, buf, sizeof(buf) - 1, &got, nullptr);
        CloseHandle(h);
        const char* want = "[Lua] line1\r\n[Lua] a\tb\r\n";
        if (got != strlen(want) || memcmp(buf, want, got) != 0) fails++;
    }
    DeleteFileA(g_lua_log_path);

    memcpy(g_lua_log_path, saved_path, sizeof saved_path);
    g_lua_log_enabled = saved_enabled;
    g_lua_log_truncated = saved_trunc;
    return fails;
}
#endif
