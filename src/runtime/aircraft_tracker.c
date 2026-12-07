/* The aircraft tracker and the saves it breaks (run_lift.py AIRCRAFT_TRACKER).
 *
 * Both games keep their aircraft in a 20 x 20 grid of lists, one per region
 * of the map (the tracker, DynamicVectorClass<AircraftClass *>[400]), so that
 * anti-air can ask "which aircraft are near here". Its Remove looks for an
 * aircraft only in the region the aircraft is in now; one that moved without
 * the tracker hearing of it stays listed in its old region after it is gone.
 * That is a bug in the original games (Ares fixed it as "Aircraft Partitioner
 * Crash"). A save then writes the dead aircraft's address, and loading it
 * finds nothing at that address: the game divides by zero there on purpose to
 * crash, and the lift, whose divide by zero gives 0, loops forever instead.
 *
 * Three fixes, by patches in the lifted code:
 *   - Remove takes the aircraft out of every region (ra2_tracker_forget);
 *   - before a save and after a load, only live aircraft stay in the tracker
 *     (ra2_tracker_clean), so a save made before this fix loads too;
 *   - a pointer in a save that names nothing becomes NULL, with a line in the
 *     log, instead of the deliberate crash (ra2_swizzle_miss).
 */
#include <stdint.h>
#include <stdio.h>

#ifdef _WIN32
#define GUEST_PTR(va) ((void *)(uintptr_t)(uint32_t)(va))
#else
#include "win32hle.h"
#define GUEST_PTR(va) hle_ptr((uint32_t)(va))
#endif

#define G32(va) (*(volatile uint32_t *)GUEST_PTR(va))

/* DynamicVectorClass<T *>: vtable, items, capacity, flags, count, growth. */
#define DV_ITEMS(v)    G32((v) + 0x04)
#define DV_CAPACITY(v) G32((v) + 0x08)
#define DV_COUNT(v)    G32((v) + 0x10)

#define TRACKER_REGIONS 400
#define TRACKER_STRIDE  0x18

/* Take `obj` out of every region's list, keeping the others in order. */
void ra2_tracker_forget(uint32_t tracker, uint32_t obj) {
    if (!obj) return;
    for (uint32_t r = 0; r < TRACKER_REGIONS; r++) {
        uint32_t v = tracker + r * TRACKER_STRIDE, items = DV_ITEMS(v), n = DV_COUNT(v), k = 0;
        if (!items || !n) continue;
        for (uint32_t i = 0; i < n; i++) {
            uint32_t p = G32(items + 4 * i);
            if (p != obj) G32(items + 4 * k++) = p;
        }
        DV_COUNT(v) = k;
    }
}

/* Keep only the live aircraft (those in `aircraft`, the game's own list of
 * them), each once, and no list longer than what it holds. */
void ra2_tracker_clean(uint32_t tracker, uint32_t aircraft, const char *when) {
    uint32_t live = DV_ITEMS(aircraft), nlive = DV_COUNT(aircraft), dropped = 0;
    if (nlive > DV_CAPACITY(aircraft)) nlive = DV_CAPACITY(aircraft);
    for (uint32_t r = 0; r < TRACKER_REGIONS; r++) {
        uint32_t v = tracker + r * TRACKER_STRIDE, items = DV_ITEMS(v), n = DV_COUNT(v), k = 0;
        if (!n) continue;
        if (!items) { dropped += n; DV_COUNT(v) = 0; continue; }
        if (n > DV_CAPACITY(v)) { dropped += n - DV_CAPACITY(v); n = DV_CAPACITY(v); }
        for (uint32_t i = 0; i < n; i++) {
            uint32_t p = G32(items + 4 * i), ok = 0;
            for (uint32_t j = 0; p && j < nlive && !ok; j++) ok = G32(live + 4 * j) == p;
            for (uint32_t j = 0; ok && j < k; j++) ok = G32(items + 4 * j) != p;
            if (ok) G32(items + 4 * k++) = p;
            else dropped++;
        }
        DV_COUNT(v) = k;
    }
    if (dropped)
        fprintf(stderr, "[savefix] aircraft tracker %s: dropped %u entries that were not live aircraft\n",
                when, dropped);
}

/* A pointer in a save that names nothing it saved. */
void ra2_swizzle_miss(uint32_t old, uint32_t field) {
    static unsigned n;
    if (n < 8)
        fprintf(stderr, "[savefix] load: pointer %08X (at %08X) names nothing in the save; set to NULL\n",
                old, field);
    else if (n == 8)
        fprintf(stderr, "[savefix] load: more pointers that name nothing; not listing them\n");
    n++;
}
