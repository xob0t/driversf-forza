# Live chapter traffic pools

DSF PC 1.04. This extends ambient selection without adding hundreds of models
to the native traffic spool list. `traffic.md` describes the original fixed
sets and their limits. The manager writes full per-chapter weighted choices
to `dsfcars/traffic/pools.bin`; the native AI file and its resident lists stay
unchanged. A pool is a set of eligible models, not a resident batch.

## Confirmed static evidence

Addresses are virtual addresses in Driver.exe. Decompiled functions and
disassembly used for this change are under `out/runtime-pool/native/` in the
`driversf-traffic-pools` worktree.

| Native code/data | Meaning and consequence |
| --- | --- |
| `00916870`, called at `0077ADCB` in `0077ADA0` | Main ambient weighted picker. Hook this call only; the second picker at `0077AF4B` retains attached-vehicle behavior. |
| `016DA940` | Pointer to native eight-byte model/float-weight pairs. The picker receives start, count and float total. |
| `00866510`, `00866320`, `0091689A..009168BB` | Seed a 72-byte RNG and draw in x87 extended precision. Multiply by total before rounding to float, then subtract float weights. |
| `[00FE7228]+758`, manager `+5CA840/+5CA844/+5CA9F0` | Active set hash, frequency and model override. Key full pools by active context; preserve overrides. |
| `[engine]+780`, `0086C5B0` | Vehicle-spec lookup. Package acceptance plus this lookup rejects invalid models; the native loaded query alone returns true for nonexistent models. |
| `[engine]+214`, `005A7860` | Traffic spooler and mission-model request. Native admission `005A6FD0` checks free capacity. Requests can queue and do not immediately mean resident. |
| `005A6EA0` | A model is resident if in traffic list `+330`, or in nontraffic list `+998` with a positive reference count. The implementation traverses each list once per pick. |
| `005A6D20` | Each loaded list has 50 nodes. Nontraffic storage is `+5B0..+998`, twenty bytes per node. The independent pending queue has fifty twenty-byte nodes at `+9AC..+D94`, header `+9A0`, live count `+9A8`. |
| `005A6FD0`, `005A6440`, `005A6480` | Admission accounts for queued requests, resident models and the single active load. Queued requests are distinct from the active loader, so several prefetch leases are valid. `005A6440` increments an existing queued load's reference count. |
| `005A6B00`, `005A7100`, `005A66E0` | RefCount checks resident, queued and active-load ownership, in that order. A zero-ref unloading resident node masks its queued reload. Release ignores the currently unloading ID; use its queued-release helper `005A66E0` for that ID before Release. The helper decrements exactly one queued reference and removes a zero-ref queue node. |
| `008D1380`, call at `008D1475` | Vehicle construction requests its own model reference. Transfer a prefetch lease by releasing exactly one reference after this succeeds. |
| `008D4B50`, call at `008D4F8A`, `005A78D0` | Vehicle destruction releases its own reference. The last release queues native unload; the mod never evicts a visible car's model. |
| `0074B7A0`, getter call `0074B8B6`, restore `0074BA20` | Replay captures model reference counts. Exclude the mod's transient lease from capture and cancel it before restore, so replay cannot recreate an ownerless lease. |
| `005A7360`, `0076FDF0` | Native reset and traffic-set change. Clear or cancel temporary ownership with these transitions. |
| `0077B2C6` | Native failed-spawn epilogue. When no eligible model is resident, return null before allocation, with the original stack cleanup. |

The hook reserves the native mission pot from prepared Lua data, one player
model and the interesting-vehicle manager's ten-model maximum at `007EB860`.
For each set/frequency, automatic added-model capacity is:

```
max(0, min(vehicle_slots - native_list_count - mission_pot_max - 1 - 10,
           50 - mission_pot_max - 1 - 10))
```

`vehicle_slots` here is the slot count the manager read from `dsfcars.ini`
when it wrote the file (header field). The game can have fewer: the slot raise
fails its preflight and stays at 35 (`mod_archive.cpp`, "vehicle slots stay
35", which also removes the provider maps' page storage), or the ini changed
after the manager ran. Each row therefore carries its reserve,
`native_list_count + mission_pot_max + 1 + 10`, and the plugin caps the row at
`min(live_cap, slots - reserve)` with the slots `slots_expected()` reports.
For fewer slots than planned that is the formula above at those slots; more
slots than planned keep the planned cap (`mod_traffic.cpp` `live_cap()`,
`runtime_traffic.py` `live_cap()`/`live_reserve()`). The plugin logs the
slot count it applies.

A numeric user streaming budget can lower that capacity. All resident package
models count toward it, including models owned by other systems. Native
admission remains authoritative. Each requested model has at most one temporary
prefetch lease. Both resident models and outstanding leases count against the
budget; a resident lease is counted once. The pending queue's fifty-node bound
also limits admission. These are capacity
reserves derived from native data, not fitted traffic-population targets.

## Spooler state and active operation (`+DAC`, `+D9C`, `+DA4`)

Confirmed-static (2026-11-15, `uv run dsff xref disp 0xdac`, `dis` of each
function below), and exercised against the native functions in the offline
fixture (`mod_traffic_selftest`: "cancel active fixture", "cancel unloading
reload fixture"). The traffic spooler `[Engine+0x214]` runs one queue
operation at a time. Its pending queue has the sentinel `+D94` and the head
`+D98`, with nodes `{prev, next, id +8, op +C, count +10}` (op 0 load, 1
unload). `005A7A50` pops the head into the active operation:

```
005a7a60  mov eax, [esi+0d98h]      ; queue head
005a7a66  mov ecx, [eax+8]
005a7a69  mov [esi+0d9ch], ecx      ; +D9C: the active operation's model ID
005a7a6f  mov edx, [eax+0ch]
005a7a75  mov [esi+0da0h], edx      ; +DA0: its op
005a7a7b  mov eax, [eax+8]          ; (eax = node+8) node+10h
005a7a7e  mov [esi+0da4h], eax      ; +DA4: its reference count
...                                 ; op 1: 005A8660, 005A7250(id), then
005a7afd  mov dword [esi+0dach], 3  ; +DAC = 3: unloading +D9C
...                                 ; op 0: 0059DB40 on +DA8 (unless +DB4 is that ID), then
005a7b33  mov dword [esi+0dach], 2  ; +DAC = 2: loading +D9C
005a7b68  mov dword [esi+0dach], 0  ; queue empty, nothing else to do: 0, idle
```

`+DAC` (state; `005A7B80` dispatches on it, `cmp eax,4; ja`, through the
table at `005A7CE0`):

| Value | Meaning | Evidence |
| --- | --- | --- |
| 0 | idle | `005A7B68` |
| 2 | loading `+D9C`; `+DA4` holds its references | `005A7B33`. RefCount `005A6B00` returns `+DA4` for it (`005a6b52 cmp [ecx+0dach],2; 005a6b5b cmp [ecx+0d9ch],esi; 005a6b68 mov eax,[ecx+0da4h]`). Request `005A6FD0` adds one (`005a6ff7 cmp ecx,2; 005a6ffc cmp [esi+0d9ch],edi; 005a7015 inc [esi+0da4h]`). Release `005A7100` takes one, and at 1 queues the unload instead (`005a7147 mov eax,[esi+0da4h]; cmp eax,1; jne 005a717a` -> `005a716d call 005a7e60`; `005a717a dec eax; mov [esi+0da4h],eax`) |
| 3 | unloading `+D9C` | `005A7AFD`. Release `005A7100` returns without a change for that ID (`005a7123 cmp ecx,3; 005a7128 cmp [esi+0d9ch],edi; je 005a719b`). Its queued reload is released through `005A66E0`, which finds the queue node with that ID and op 0 and drops one reference (`005a66f5 cmp [eax+8],esi; 005a66fa cmp [eax+0ch],0; 005a670d dec [eax+10h]`) |
| 4 | set from `005A7930` (`005A7956`, `005A7998`); not used by the plugin | |
| 5 | reset: no model lists, nothing to request or release | Constructor `005A6D20` sets it (`005a6ded mov dword [esi+0dach],5`), and reset `005A7360` sets it on exit (`005a7480`) and returns at once when it already holds (`005a7363 cmp [esi+0dach],5; je 005a748b`). Request `005A7860` returns false at 5 (`005a7863 cmp [esi+0dach],5; je 005a78c5` -> `xor al,al; ret 4`), release `005A78D0` returns (`005a78d3 cmp ...,5; je 005a792b`) |

So the picker leaves the native pick alone at 5 (`decide()`), and
`forget()` releases its leases only when the state isn't 5. For the ID being
unloaded (state 3) it calls `005A66E0` before Release, since Release would skip
that ID and leave the reload's lease.

## Selection and file contract

Use the existing manager's road-weight rules over the entire selected pool.
For each spawn, draw from those full weights with the native seeded RNG.
Request an unavailable added choice if there is room and that model has no
prefetch outstanding. Several different model loads can queue concurrently.
While it loads, draw among resident models in the same native/added group
using the next RNG result. If that group is cold, temporarily use the other
group. With both groups resident, the configured group shares remain intact.
Model shares during loading depend on residency; preview shares describe the
full configured pool, not a guarantee for each short stretch of road.

When all eligible added models fit in the budget, retain ordinary weighted
resident reuse. When they do not fit, prioritize fresh models: after one
successful primary birth of an added model, exclude it from further births
until native owners finish with it. Several served models can drain together.
The first model to finish loading cannot fill an entire road while peers load.
Ready prefetches still receive their first birth, so their temporary owners do
not prevent retirement indefinitely. Vanilla models fill loading gaps.

This is an explicit selection policy for the requested variety, not a claim
about vanilla's picker or a fitted engine constant. It trades short-term Forza
share for turnover when the entire pool cannot be resident. Existing cars keep
their references and disappear through native cleanup. The last release makes
room for another full-pool choice. There is no timer or forced deletion.

Each lease is released exactly once after construction succeeds or when its
context is cancelled. Replay capture excludes every owned lease. Reset drops
tracking because native reset owns the references; set changes and replay
restore cancel requests before calling their original functions. The unloading
reload exception above is exercised against actual native queue helpers.

The file starts with `DSFPOOL2`, then row, pair and package-ID counts and the
vehicle slots the caps were planned for. Package IDs are u32. Rows are 40
bytes: nine u32 fields for set hash, frequency, native start/count, native
fingerprint, choice start/count, live capacity and reserve, then float total. Pairs are twelve bytes: model ID, float weight and flags
for package model or native model added from another set. Reuse identical
pair blocks across rows. Reject invalid bounds, nonfinite/negative weights,
unknown flags and IDs outside the package base-ID domain below 1000.

FNV-1a over the original twelve-byte range and its eight-byte pairs detects
stale or externally changed native weights. A mismatch leaves that row native.
The separate binary marker `DSFCARS-TRAFFIC-POOLS: 2` lets the manager detect
support without changing car-package capabilities or rebuilding car assets.
Patch sites are checked as a group before installation; missing pool files
install no traffic hooks. The original native 40-entry selector buffer never
receives the large pool.

## Verification so far

The mapped-executable fixture runs the actual native RNG/picker for 10,000
full-pool seeds and 10,000 resident-filtered seeds. Another 10,000 seeds
check that residency fallback preserves the selected native/added group.
It exercises actual native request/release counts, last-release unload
queuing, replay capture and restore, native reset, the no-model spawn
epilogue, malformed files and atomic patch preflight. All pass in
`out/runtime-pool/build-v3.log`.

Python tests verify all 721 candidates in serialized rows and previews,
distinct pools for chapters sharing native ranges, unchanged original AI,
legacy-copy removal, plugin compatibility and existing share/disable rules.
`out/runtime-pool/python-runtime.log` records 36 targeted tests passing.
The final suite passed 783 tests with lint, formatting and ratchet checks in
`out/runtime-pool/tests-final-full.log`. The tracked branch's native test passes
in `out/runtime-pool/build-branch-final.log`; the installed combination with
the provider-map fix passes in `out/runtime-pool/build-v6.log`. The withdrawn Tk window check in
`out/runtime-pool/gui-smoke.log` confirms 721 entries for every chapter.

The 24-model prototype drove in `vm1-20261110-110943` without a recorded
fault. It made 25 prefetch requests and 24 native reference handoffs.
The full 721-model binary has 280 context rows and 109,917 deduplicated
weighted choices in 1,331,988 bytes. Every story chapter has 721 candidates;
the final 60-slot configuration reserves ten kind-0 slots for interesting
vehicles as well as ten nontraffic nodes. This is conservative when the
interesting vehicles are themselves Forza models, since they also count
against the added-model quota.

The first full-roster run, `vm1-20261110-114332`, transferred 19 distinct
models but its driving probe stopped during chase view and the screen went
black. Rendering continued and the harness recorded no crash. This is not
accepted as a successful drive. Full-roster runtime validation remains open.

The updated group-preserving selector, `vm1-20261110-150100`, drove the
vanilla probe with 99 speed samples before the same black-screen stall.
Twenty distinct primary prefetches transferred and one additional package
model was constructed. A read-only spooler snapshot at 15:07:03 showed
18 traffic nodes and 28 nontraffic nodes, state zero and an empty pending
queue. The outstanding prefetch, model 801, had one resident reference.
Provider maps had crossed their 45 inline nodes. This correlation does not
establish whether the map extension, loading callbacks or another subsystem
caused the stall.

The attempted 45-slot control, `vm1-20261110-151125`, hit the same stall with
67 speed samples. Its custom pool-file override was skipped by the harness:
the overlay was suppressed for that path, but the harness only installs
known archive overrides and root files. The plugin logged its feature marker
but never logged pool parsing or hook installation. This was therefore a
native-selection control, not a 45-slot live-pool test. The stall reproduces
with no traffic hooks installed; it is not evidence against the live selector.

Two further straight-throttle controls also stopped: `vm1-20261110-151925`
with runtime pools explicitly off, and `vm1-20261110-152715` with package
loading off, no overlay and native 35 slots. No cause is established. This
also rules out attributing the stall solely to roster size or provider-map
growth. The measured route below avoids relying on an uncontrolled drive.

**Confirmed runtime turnover:** `vm2-20261110-153433` uses the existing
`drawdist.lua` traffic route, the full binary filtered to 24 accepted package
models, added IVs off and a deliberately small three-model streaming budget.
Initial primary models were 15, 10 and 3. The selector stopped new births of
15 at 15:35:17. Native cleanup released it at 15:36:20, then models 2 and 20
loaded and spawned, followed by 15 again. Five distinct primary models used
three resident slots, with six successful request-to-vehicle transfers and
no recorded crash. The test never forced a model reference to zero or removed
a visible vehicle. This verifies actual admission beyond the initial batch.

The route is the repository's existing controlled 1500 m movement at 20 m/s,
starting at its measured industrial straight. Its timing and test budget are
test stimuli, not production streaming rules. Production has no timer.
Full-roster route validation is recorded separately when complete.

**Full-roster eligibility confirmed, long drive still open:**
`vm2-20261110-154634` logged `validates 721 of 721 positive package choices`
from the actual package-acceptance and native VSCT queries. It constructed
18 distinct primary Forza models while resident package counts fell and new
requests were admitted as the player changed roads. The controlled route
stopped logging at t=27.84 and the screen went black, with C++ frames still
rendering. No crash was recorded. This does not pass the long-drive check.
The VM controls and unresolved pause are recorded on
[#589](https://github.com/xob0t/driversf-forza/issues/589#issuecomment-6767935567).

The owner requested installation for testing. The installed test build uses
this module plus PR #590's provider-map fix and retains the owner's 60 slots.
Its DLL SHA256 is `524975fb8d4a8c1da0cf363ae8fe4ae9c29acf41cf405e5ce6ee00d6b45c5028`.
`out/runtime-pool/installed-survey.json` verifies 721 positive package choices
in every one of 280 rows, 721 enabled cars, removal of the static AI copy and
slot marker, and all 16 original uninstall-manifest entries with matching
plugin/ini hashes. Before, chapters had 20 to 25 fixed Forza models; after,
all nine story chapters have 721 live candidates and 15 to 21 added-model
resident slots, with Chapter 7 at 18. The renderer and car assets were not
changed. The installer-helper backup is `out/runtime-pool/host-20261110-154922`.

Regenerate settings with the car manager after changing the native vehicle
slot limit. Full-roster host driving, replay transitions and mission/chapter
transitions remain to be verified before removing the PR's draft status.

**Car-management failure handling:** automatic `Manager.save()` refreshes use
`write(strict=False)`, log unavailable live-pool updates and independently
refresh IV settings when possible. Missing AI/scripts, an older plugin or
traffic-file IO failures cannot abort unrelated install/enable/remove work
or mask an install rollback's original error. Explicit CLI traffic edits
and GUI Apply remain strict, write files before saving settings, and restore
their prior settings on failure. `out/runtime-pool/review-targeted.log`
records 78 relevant tests passing; the final full-suite log includes these
regressions. Native code, installed DLL and pool membership are unchanged by
this review fix.

## Host feedback and concurrent turnover correction

The owner's host drive disproved the earlier selection policy's practical
variety. `out/runtime-pool/user-20261110-235909/dsfcars.log` records only 41
distinct constructed Forza models in about thirteen minutes. The first model,
668, became available at 16:35:11.118; the next at 16:35:11.418. During that
gap every added-group fallback could select 668. After filling the cache,
retiring only one model at a time restricted admission to that model's cleanup
latency. The owner observed an initially identical road population and a
small recurring selection with rare additions. Eligibility alone did not
verify the intended behavior.

The corrected module uses the concurrent requests and per-model retirement
policy described above. New native decompilations are in
`out/runtime-pool/queued-requests/`. Both the branch DLL and its combination
with PR #590 pass the mapped-executable tests in
`out/runtime-pool/build-branch-v8.log` and `out/runtime-pool/build-v8.log`.
New fixtures check multiple actual queued loads, duplicate-demand ownership,
in-flight budget accounting, cancellation during load and unload, concurrent
retirement, suppression of the first ready model's repeated births, and
replay capture/restore with two independent leases. All pass.

The final Python suite passed 783 tests in 136.587 seconds, including lint,
format and ratchet checks, process exit zero, in
`out/runtime-pool/tests-v7-full.log`. The GUI copy now explains vanilla filling
loading gaps. A subsequent targeted lint/format check passed after that copy
change.

`vm2-20261111-002000` queued models 15, 14 and 7 in the same update, before
any was ready. Each received one primary birth. With three added-model slots
and 24 accepted packages, the run made seven requests and seven handoffs for
seven distinct models, and recorded four native retirements. It later stopped
at route t=11.52 and became black. `vm1-20261111-002025` accepted 721/721
choices, queued eighteen initial models and constructed all eighteen without
reusing a served model. Four models retired together at 00:24:14.517, followed
by request 324. Its route stopped at t=0.96 and became black. Neither run
recorded a crash, but neither completed the route. These establish concurrent
admission and initial repeat suppression, not full-roster long-drive success.
The unresolved VM pause and earlier controls remain on #589.

The corrected combined test DLL was installed through `tools/install.ps1`
helpers with SHA256
`70cfc4d9a66f0b8aa139a971e5e4df15eb733dc215502ff7c2731fbc134d448c`.
Backup: `out/runtime-pool/host-20261111-002827`.
`out/runtime-pool/installed-v8.json` and `installed-v8-survey.json` verify the
DLL hash, unchanged INI, sixteen manifest entries and 721 positive candidates
in all 280 rows. This update changes only the installed DLL. Chapter budgets,
manager settings, assets and renderer stay as they were.

**GUI failure rollback review:** every explicit GUI traffic edit now supplies
its mutation to `save_traffic`, which snapshots the shared settings inside the
worker before mutating and restores them on `SystemExit`, `ValueError` or
`OSError`. This covers IV Apply, car traffic toggles, pin/unpin, chapter Apply
and reset, ambient off and the retained legacy shuffle handler. Strict write
errors still reach the worker's error log. Regression tests exercise every
handler with each failure type, deferred mutation, dictionary identity,
successful IV persistence, and the reported old-plugin failure followed by an
unrelated car save. The installed native DLL and pool data do not change.

## One-model roads report (2026-11-13): cause found 2026-11-14

The owner's host log (Epilogue free roam, 721 packages, 60 slots, a copy in
the coordinator's temp folder) ends with roads "almost all Mazda RX-7". The
RX-7 is ID 3. The pool requested about 45 distinct models a minute to the
end and never repeated its own requests.

**What the logs show.** In both host reports the model that filled the roads
is the player's car. A shift reads a car's interior and exterior entries
(`id + 1000`, `id + 2000`), which no traffic request does. Those unrequested
reads are ID 3 at 18:19:36 on 2026-11-13, and ID 668 at 16:35:20 in
`user-20261110-235909` (the earlier "initially identical road population"
was 668). ID 3 was served once at 18:19:17 and never retired: the player
drove it until the log ends.

**What `decide()` can and cannot do (confirmed-static).** A served added
model is marked retiring at its first construction (`retain`, call
`008D1475`). Fallback draws skip retiring models, and only an observed native
unload clears the flag. So the picker gives an added model one birth per
residency. `forget()` used to clear every retiring flag. That let each
resident served model take one more birth: a real defect, but bounded, and
not a flood. Now `forget()` keeps the flags. The native fixture's lifecycle
case reproduces the reuse with the old code (4 failures) and passes with the
fix.

**Other spawners (confirmed-static).** `00916870` has two callers: `0077ADCB`
(hooked) and the attached-vehicle draw `0077AF4B` (native weights, vanilla
models only). The spawn `0077ADA0` creates the picked model. (Corrected 2026-11-14:
construction `008D1380` requests the model of the spec that the spec manager
returns for it, and that can be another resident model; see "Cause" below.) Vehicles made outside the picker:

| Creator | Model source |
| --- | --- |
| `007EBB20` (call `007EBBED`) | interesting vehicles: region lists, at most 3 cars per model |
| `00801A80` via `008018B0` | a Lua-weighted list (`00685040` adds entries) |
| `0082FF20` (call `00830092`) | its own model `+0xC8`, or the player's selected car `[[engine+754]+78]` |
| `008D88E0` (request `008D8A9C`) | model change of a live vehicle (car swap, `008DA680`) |
| `0074E010`, `006547A0`, `007A6090`, `007BEE90`, `007F4C70`, `007EEA00`, `0081ABD0`, `008DA2F0` | not decoded |

So the copies of the player's model come from one of these, or nearby
traffic is drawn with the player's data. The second is untested: the
player's interior and exterior entries are the only resident kind-1 and
kind-2 entries.

**Runtime so far.** The diagnostic plugin (branch `diag/live-pool-spawners`)
logs the following:

- every added-model birth not made by the picker, with the return address of
  the vehicle-creation call `008C5C80`;
- the model's reference count and the player's model at that birth;
- model changes;
- a births-by-spawner summary every 30 s;
- vehicle spec pointers (`vehicle + 5B4`) shared by two models.

`vm1-20261113-200311` (probe ID 3, traffic on, full roster) recorded 292
births in its first 35 s: 279 from this picker through `0077AE6A`, 3
interesting vehicles (`007EBBF2`), 5 from the Lua list (`00801B58`), 5
outside `008C5C80`, and no spec alias. It then stalled on the pause menu
(#589) before the player drove, so the one-model case is not reproduced
yet. The host run with that plugin decides between a spawner and a drawing
fault.

### Cause (2026-11-14)

**The spawning path (confirmed-static, confirmed-runtime).** No spawner asks
for the player's model. Vehicle construction `008D1380` takes its spec from
the spec manager `[Engine+0x778]` (`get(id)`, vtable `00E395D0` +0x14 =
`0086B9E0`, called at `008D1405`), and requests the reference of *that
spec's* model (`008D144A`, `008D1475`). When the manager has no spec for the
ID, `get()` returns the first listed spec. Its map is sorted by ID, so that is
the lowest resident ID: the owner's RX-7, ID 3, in every census below. The
decode, the addresses and the fixture are in `traffic.md`, "Vehicle spec
manager map". Two things make the picker ask for an ID the manager lacks:

1. **A listed model that hasn't registered.** `decide()`'s readiness copied
   `005A6EA0`: listed and referenced. A spooler request lists the model at
   once, and its spec registers only after its UPVH loads. So for a model
   loading again (a native request: here an IV's), every pick gave an RX-7.
   And since the birth was model 3, `retain()` never marked the picked model
   served. The picker kept choosing it: one decision, repeated for the whole
   window. This is why model 3 is "0 picked, retiring" in the summaries.
2. **The map's 46th node.** The spec map holds 45 nodes inline and its
   append has no end check. Node 46 overwrites the list's sentinel and cuts
   the IDs below the new one out of the list, so their lookups miss for good.
   `vm1-20261114-132735`'s flood began in the 30 s after the ID maps reached
   46 nodes (13:31:27; the spec map tracked ED/EF exactly in every
   census below) and held for 4.5 minutes. The fixture's shipped-code
   reproduction gives the cut-off IDs the successor of the 46th instead of
   ID 3, so how the head became 3 in that run is not reproduced; no run with
   the shipped map passed 45 again.

**Runs** (VM, the owner's installed overlay as in the 2026-11-14 PR comment,
probe ID 3, traffic on, 60 slots; run folders under
`%LOCALAPPDATA%\Temp\dsfforza-wsb\runs\`; plugin `diag/live-pool-specs`
and `diag/live-pool-specs-fix`, which log every `get()` that returns another
model, with its caller, the spawner and `decide()`'s answer, and a census of
the spec map):

| Run | Build | What | Births (picker) | Model 3 births |
| --- | --- | --- | --- | --- |
| `vm1-20261114-132735` | before (409771a7) | the flood: stuck at a barrier | 2313 (1192) | 999, up to 128 of 143 per 30 s |
| `vm1-20261114-142148` | before + diag | standing 6 min | 1688 (1589) | 0; spec map peak 45, 0 fallbacks |
| `vm1-20261114-143150` | before + diag | driving 9 min | 1871 (1783) | 0; peak 45, 0 fallbacks |
| `vm1-20261114-151912` | before + diag | standing, `-AheadIds 4,5,6` | 1546 (1453) | 3: the ahead cars, refused by the spooler, built by the Lua spawner `006707E4` as model 3 |
| `vm2-20261114-151915` | spec map fix + diag | driving 9 min | 2645 (2405) | 71: 68 ambient, 3 IV, from 116 picked before its spec registered (15:28:27 to :48); 3 IV births from 159 at 15:26:49 |
| `vm2-20261114-153702` | both fixes + diag | driving 17 min | 3597 (3330) | 3, all IV (`007EBBF2` asking for 150 without a spec); 0 ambient fallbacks |
| `vm2-20261114-155816` | both fixes + diag | standing 11 min (0 mph) | 2004 (1885) | 3, all IV (236 without a spec); 0 ambient fallbacks |
| `vm2-20261114-161449` | both fixes + diag | driving, then the #584 Epilogue switch (`409E0517/0 validates 721 of 721`) | 2703 (2615) | 0; no fallback at all |

None of those runs passed 45 spec nodes (peaks 44 to 45). The first
in-game check of the extra page is under "Expanded spec pool" below.

**Fix.** (1) `decide()` counts a listed model as spawnable only when `get(id)`
returns that model's own spec, the test construction applies
(`mod_traffic.cpp`, `spec_ready`). (2) The spec map continues past 45 in
page storage, as ED/EF do (`vehicle_maps.cpp`, the call at `0086BE67`).

**Follow-up.** The IV spawner `007EBB20` builds its model from `get()` with no
check (`007EBB72`), and asked for models whose spec was gone or not yet
registered: 159 and 150 above, 3 births each. That is a native spawner and the
live pool doesn't decide it. See the later pool exhaustion evidence in
`traffic.md`, "Vehicle spec manager map".

### Expanded spec pool (#624, 2026-12-15)

The class-0xF8 allocator blocked registration before the unpatched map
could reach its 46th node. `vehicle_maps.cpp` now gives it one object per
raised kind-0 slot above 45. The slot reserve, streaming caps and weights
are unchanged. The readiness check still covers the window before UPVH
registration. `spec_room()` reads the pool's own count and used flags, so
it can admit a lease when only an extra object is free. For the allocator
and registration evidence see `traffic.md`, "Vehicle spec capacity with
raised slots".

The 60-slot VM overlays used identical manager-generated DSFPOOL2 files
(SHA256 `f124e77a6066ebb8035e829eec52b542097689ebc2fbeb86732fe3ec109ab496`).
All 280 rows included all 721 positive package IDs. All 16 Chapter 7 rows
(`47EB4D0E`) retained a cap of 18 and reserve of 42. With eight extra
mission requests, the original allocator in `vm1-20261215-161550` allowed
45 specs. Of 39 picker leases, 38 transferred. The picker released 444
after it loaded without a spec. With the larger pool, `vm1-20261215-161150`
reached 52 specs. All 46 picker leases transferred. Of 1,028 picker births,
285 occurred above 45 specs, including 19 for models whose latest
registration took place above 45.

The offline replay fixture runs capture `0074B7A0` and restore `0074BA20`
with the traffic hooks installed at the 60-slot admission boundary. The
snapshot held 18 traffic IDs and 41 other IDs with one reference each.
The last had two references before capture, including the picker's lease.
Restore removed the lease, copied all 18 traffic requests and left all
41 native references at one. An unrelated active unload (state 3) kept
`005A79F0` from starting disk I/O during the test. This covers replay
accounting only. It does not exercise playback in the game.

### Transition queue and replay scratch bounds (2026-12-15)

Three `TrafficSpooler` transition bugs were decoded (confirmed-static against
`Driver.exe` 1.04) and fixed in `tools/asi/src/mod_traffic.cpp`:

1. **Replay 50-node scratch list (`005A69B0`).** Both capture (`0074B876`) and
   restore (`0074BA8C`) call `005A69B0` with a 50-node scratch list
   (`(0x264 - 0xC) / 12 = 50`). It appends every positive-refcount node in
   `+0x998`, every queued load (`op == 0`) in `+0xD94`, and the active load
   (`state == 2`) before `capture_refs` removes our prefetch lease.
   `lease_room()` now refuses a live-pool request once `retained + active_load +
   queued_loads >= 50` (or `+0x9A8 >= 50`), verified in the offline replay
   fixture.
2. **Unload completion sentinel erasure (`005A7C62`).** At unload completion
   (`005A7B80`, state 3), `005A7C4E` calls `005A7E90` (`find` on `+0x998`) and
   passes the result straight to `006D2710` (`list::erase` on `+0x5A4`) without
   checking `!= sentinel (+0x998)`. When the unloaded model has already left
   `+0x5A4`, `006D2710` unlinks the sentinel, turning `+0x998` into a
   sentinel-less cycle; the next replay capture (`0074B876 -> 005A69B0`) walks
   the cycle forever and overflows the stack at `005A6A16` (reproduced live in
   `vm1-20261215-173858` and offline in `erase-before.log`). `erase_resident`
   at `005A7C62` skips `006D2710` when `node == list + 0x3F4` (`+0x998`).
3. **Traffic switch while queue non-empty (`005A7A39`).** `setTrafficSettingsName`
   (`0076FDF0`) calls `0076FB60(false)`, destroying active traffic vehicles and
   queueing unloads in `+0x9A0` (`+0x9A8 > 0`) while `state` (`+0xDAC`) is still
   `0`, and immediately calls `005A79F0` (`RequestTrafficVehicles`). `005A79F0`
   only checks `state == 0` (`005A7A2F`) before calling `005A7490`, which strips
   overlapping models from `+0x5A4` (`005A776E..005A77D4`) while their queued
   unloads stay in `+0x9A0`. When those unloads later pop in `005A7A50`, they
   unload models from the new traffic set and complete at `005A7C62` with no
   `+0x5A4` node. `start_traffic_set` at `005A7A39` defers `005A7490` when
   `+0x9A8 != 0 && +0xC8 != 0` and calls `005A6BE0` so `005A7B80 -> 005A7A50`
   drains `+0x9A0` first and enters `005A7490` at `005A7B59`
   (`AllTrafficVehiclesLoaded` `005A63B0` already checks `+0xC8 == 0` and stays
   false until `005A7490` runs).

**Runtime verification** (VM 1, 60 slots, 721-package overlay, probe ID 3,
8 mission vehicles requested/released + mid-drive Epilogue and Chapter 7
switches):

| Run | Build | Switches | Outcome |
| --- | --- | --- | --- |
| `vm1-20261215-173858` | before | Chapter 7 → Epilogue | crashed `C0000005` at `005A6A16` (write `001B0008`, caller `0074B87B`, `ebp=639`) seconds after Epilogue switch |
| `vm1-20261215-181532` | after | Chapter 7 → Epilogue → Chapter 7 (same script) | `stage=finished`, 0 crashes; deferred Epilogue switch (`15 models`, `18 queued ops`), 41 unique Forza models |
| `vm1-20261215-182323` | after | Chapter 7 → Epilogue → Chapter 7 with `AllTrafficVehiclesLoaded` wait + `setTrafficOnOff(true)` | `stage=finished`, 0 crashes, 0 absent-resident erases; deferred both switches (`19` and `20` ops), both loaded in 9–10 ticks, both validated `721 of 721`, **82 unique Forza models** (66 retired) |

