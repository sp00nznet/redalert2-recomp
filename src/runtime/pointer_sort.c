/* A faster sort for the list a load looks old pointers up in (run_lift.py POINTER_SORT).
 *
 * While a save loads, both games keep a list of (old address, new object)
 * pairs, kept sorted by the old address so that a lookup can halve its way
 * through it (DynamicVectorClass::Find on a sorted vector). Adding a pair
 * appends it and marks the list unsorted; the next lookup sorts the whole list
 * again with the C library's qsort. Every infantry's load does such a lookup
 * between additions, so a mission with many infantry sorts a long list once
 * per soldier: one Yuri's Revenge save spent 90 seconds on its loading screen
 * that way under the lift.
 *
 * The list is sorted but for what was added since the last sort, at its end.
 * ra2_sort_pairs sorts only that tail and merges it in, with the same order
 * (by the old address as a signed number, the games' own compare function),
 * so a lookup finds the same entry. Ties keep their order; qsort's
 * would not, but each old address is in the list once.
 */
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#define GUEST_PTR(va) ((void *)(uintptr_t)(uint32_t)(va))
#else
#include "win32hle.h"
#define GUEST_PTR(va) hle_ptr((uint32_t)(va))
#endif

typedef struct { int32_t key; uint32_t value; } pair_t;

static int by_key(const void *a, const void *b) {
    int32_t x = ((const pair_t *)a)->key, y = ((const pair_t *)b)->key;
    return x < y ? -1 : x > y;
}

void ra2_sort_pairs(uint32_t base, uint32_t count) {
    if ((int32_t)count < 2 || !base) return;
    pair_t *p = GUEST_PTR(base);
    uint32_t sorted = 1;
    while (sorted < count && p[sorted - 1].key <= p[sorted].key) sorted++;
    if (sorted == count) return;
    uint32_t tail = count - sorted;
    if (tail > sorted) { qsort(p, count, sizeof *p, by_key); return; }   /* mostly new: sort it all */
    pair_t *t = malloc(tail * sizeof *t);
    if (!t) { qsort(p, count, sizeof *p, by_key); return; }
    memcpy(t, p + sorted, tail * sizeof *t);
    qsort(t, tail, sizeof *t, by_key);
    /* merge from the back: the sorted head stays in place, the tail comes from t */
    uint32_t i = sorted, j = tail, k = count;
    while (j) {
        if (i && p[i - 1].key > t[j - 1].key) p[--k] = p[--i];
        else p[--k] = t[--j];
    }
    free(t);
}
