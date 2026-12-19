// Non-spinning rear uprights. See research/wheels.md, "Non-spinning calipers".
// In Driver 1.04 the normal transform loop already maps roles 157/158 to
// wheels 3/1 without spin. The clean loop tests only 1/155/156 before
// calling the same routine. Extend just its last conditional branch.
#include "patch.h"

namespace {
constexpr uint32_t kSite = 0x008A45B8;
constexpr uint8_t kOriginal[] = {
    0x0F, 0xB7, 0x46, 0x0A,                   // movzx eax, word ptr [esi+0Ah]
    0x66, 0x83, 0xF8, 0x01, 0x74, 0x18,       // role 1
    0xBA, 0x9B, 0, 0, 0, 0x66, 0x3B, 0xC2, 0x74, 0x0E,  // 155
    0xBA, 0x9C, 0, 0, 0, 0x66, 0x3B, 0xC2,    // 156
    0x0F, 0x85, 0x7D, 0, 0, 0,                // jne skip
};
constexpr uint32_t kStart = 0x008A459C;
static_assert(kStart + sizeof kOriginal == kSite + 6);

// ESI is the current 0x50-byte UPVH record. ZF still holds the result for
// 156. EDX is overwritten on both paths before its next use. Keep ECX (mask)
// and EDI (matrix) intact. The swapped MODL UID bytes at +3/+5/+6 select
// our dedicated hub counter range (hubs.py) even after package ID remapping.
// Checking the live record also covers a merged archive with packages off.
__declspec(naked) void dispatch()
{
    __asm {
        je update_hub
        cmp ax, 157
        je rear
        cmp ax, 158
        jne skip_hub
    rear:
        cmp word ptr [esi+8], 1
        jne skip_hub
        cmp byte ptr [esi+3], 02Dh
        jne skip_hub
        cmp word ptr [esi+5], 0F012h
        jne skip_hub
    update_hub:
        mov edx, 008A45BEh
        jmp edx
    skip_hub:
        mov edx, 008A463Bh
        jmp edx
    }
}
}  // namespace

void mod_rear_hubs_init()
{
    if (!check_bytes(kStart, kOriginal, sizeof kOriginal) ||
        !patch_jmp(kSite, reinterpret_cast<void*>(dispatch), 6, kOriginal + (kSite - kStart))) {
        dsf_log("rear hubs: incompatible clean transform loop, leaving it unchanged");
        return;
    }
    dsf_log("rear hubs: active for tagged UPVH parts 157/158");
}

#ifdef DSF_OFFLINE_TEST
// Exercise the actual installed branch in the offline image. Replace only
// its two exits with tiny return stubs and restore them before any other test.
#include <string.h>
static int run_role(const uint8_t* record)
{
    int result;
    __asm {
        push esi
        mov esi, record
        mov eax, 008A459Ch
        call eax
        mov result, eax
        pop esi
    }
    return result;
}

int mod_rear_hubs_selftest()
{
    if (*(uint8_t*)kSite != 0xE9) return 1;
    uint8_t* yes = (uint8_t*)0x008A45BE;
    uint8_t* no = (uint8_t*)0x008A463B;
    const uint8_t one[] = {0xB8, 1, 0, 0, 0, 0xC3};
    const uint8_t zero[] = {0x31, 0xC0, 0xC3};
    uint8_t saved_yes[sizeof one], saved_no[sizeof zero];
    memcpy(saved_yes, yes, sizeof one);
    memcpy(saved_no, no, sizeof zero);
    memcpy(yes, one, sizeof one);
    memcpy(no, zero, sizeof zero);
    int errors = 0;
    uint8_t record[0x50] = {};
    for (int role = 0; role <= 258; ++role) {
        *(uint16_t*)(record + 10) = (uint16_t)role;
        for (int kind = 1; kind <= 5; ++kind) {
            record[8] = (uint8_t)kind;
            for (int tag = 0; tag < 4; ++tag) {
                record[3] = tag & 1 ? 0x2D : 0;
                record[5] = 0x12;
                record[6] = tag & 2 ? 0xF0 : 0;
                bool rear = (role == 157 || role == 158) && kind == 1 && tag == 3;
                bool vanilla = role == 1 || role == 155 || role == 156;
                if (run_role(record) != (rear || vanilla)) ++errors;
            }
        }
    }
    memcpy(yes, saved_yes, sizeof one);
    memcpy(no, saved_no, sizeof zero);
    return errors;
}
#endif
