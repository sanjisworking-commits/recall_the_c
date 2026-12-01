# Rb-1a — evidence

Record: `docs/design/milestones/M8-Rb1a.md`.

There are no screenshots: this batch changes no page. The evidence is a read-back of every recorded page at the accepted M8-Ra head and at the Rb-1a head, compared row by row.

| Folder / file | What it is |
|---|---|
| `tools/readback_spaced.py` | runs the unmodified `m8/tools/readback_m8.py` with every save at least a second apart (why: below) |
| `readback-spaced-baseline-5385030/readback.json` | the accepted M8-Ra head, read with it on 2026-12-02 |
| `readback-spaced-candidate-d4fc43b/` | the Rb-1a head (source `fa5b058`, tests `d4fc43b`), read the same way the same day |
| `readback-spaced-diff.json` | `m8/tools/diff_readback_m8.py` over the two: **362 page rows identical, 0 changed, 0 in one only** |
| `unspaced-runs/diff-run1-d4fc43b.json`, `diff-run2-d4fc43b.json` | the same comparison from two runs of the tool *without* the spacing, each reporting two rows whose body differs and no recorded field does |

Both read-backs are served by the application's own test client from a throwaway local database. No provider call is made and no hosted environment is read.

## Why the saves are spaced

**The M8 read-back is not the same on every run, on any commit.** Found on 2026-12-02 while verifying this batch.

- Two full runs of `readback_m8.py` at `d4fc43b` each reported two changed rows against the accepted head: the Playground home and Manage laws of one `monthly` state — `cancel_at_end` in the first run, `scheduled_downgrade` in the second. The five other full runs made that day — two of the accepted head, three of earlier states of this branch — showed no such difference.
- Read on their own, those pages gave the accepted head's hashes on six runs out of six, in both checkouts.
- Rendered once with the tool's saves as fast as it makes them and once with a 1.1-second pause before each save, **both checkouts** gave the same two pairs of hashes:

  | Saves | Playground home | Manage laws | Accepted head `5385030` | Rb-1a |
  |---|---|---|---|---|
  | within one second | `3bce4d455f2ba837` | `8feb3d46dec100d5` | yes | yes |
  | a second apart | `fa0d3e9748d1d8ce` | `9ea746581c22e4af` | yes | yes |

  The second pair is exactly what the odd runs recorded.
- The difference between the two renderings is the **order of the two law cards** (NDPS and BNS) on those pages; nothing else. The stored time a law was added has one-second resolution, and the order depends on whether the two times are equal.

So the variation belongs to the read-back tool's speed, not to this batch: its saves usually fall inside one second and sometimes straddle two. A person cannot add two laws within a second, so the order with the saves apart is the one real accounts have, and that is the order the spaced read-back compares.

Not changed here: `readback_m8.py` itself, and the pages' ordering. Whether the ordering of two laws added in the same second should be made explicit is recorded in `M8-Rb1a.md` §7 as an observation for the programme; earlier comparisons made with the unspaced tool (M8-Ra) reported no difference and are not affected by this note, but a future unexplained two-row difference on these pages should be checked against it first.
