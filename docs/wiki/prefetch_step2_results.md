# Step 2: speculative page prefetching for a Wikipedia research agent

Measured 2026-12-01, one machine, local qwen3:8b. 40 questions × 2 conditions = **80 episodes,
80/80 `ok`, none hit the 15-call cap, nothing excluded**. Plan and sample committed before the
run (`82a1ef0`, `4f422d4`, `caa4606`); analysis script committed before the numbers existed
(`683767d`).

## Read this first: the run hit Wikimedia's rate limits

**23 of 191 API calls (12 %) returned HTTP 429** after exhausting four retries with exponential
backoff, and the agent was handed the rate-limit notice as if it were page text — a 274-byte body
with an empty extract. **18 of 80 episodes contain at least one 429**, split almost evenly between
conditions (9 and 9, 11 and 12 calls).

Those calls took **8+ seconds of backoff each**. The quantity this experiment set out to measure
is a 0.35 s fetch. The noise is more than twenty times the signal, so **the headline timing
comparison is not trustworthy** and is reported below with that stated rather than buried.

This is also an etiquette failure, not merely a data problem: the configured rate — 2 concurrent
requests, 100 ms minimum gap — was more than the API tolerated for this client, and the prefetch
condition made 2.43× the requests of the baseline. The operator chose a generic User-Agent with
no contact address, and Wikimedia applies tighter limits to clients it cannot identify, so that
choice has a measured cost here. **No re-run was attempted.** Re-running would be another ~500
requests to a service that has just refused us.

## The byte-identity mismatches are explained, and prefetching is not at fault

7 of 23 served bodies failed the post-hoc byte-identity check. All 7 are rate-limit artifacts,
not stale or wrong content:

- For `Roxie Hart (film)`, `Westland New Post`, `Banlieue` and `The Green Hornet (TV series)`,
  repeated fresh fetches today return **the prefetched hash**; the *verification* fetch was the
  429.
- For `Rochester Hills, Michigan`, `Jesuit missions in North America` and `C. P. Ellis`, the
  *prefetch* was the 429 and the verification was good.
- A 429 body embeds a unique `request-id`, so two 429s never hash alike. That is why a title can
  look unstable across consecutive fetches.

**No prefetch served stale or altered page content at any point.** The checking procedure found
real corruption, just not the kind it was designed to find.

## Results

| | none | prefetch |
|---|---|---|
| median total latency | 17.35 s | 17.25 s |
| median time fetching | 1.11 s | 0.98 s |
| fetch share of task time (median) | 7.3 % | 6.9 % |
| fetch share of task time (pooled) | 21.9 % | 19.4 % |
| opens | 29 | 30 |
| episodes with no open at all | 13 | 11 |
| exact match | 0.325 | 0.300 |
| F1 | 0.381 | 0.380 |
| API requests in episodes | 150 | **365** |

The pooled fetch share (≈20 %) is far above the median (≈7 %) because the 429 backoffs land in it.
The median is the better estimate of what fetching costs when the API is answering.

**Hit rate: 23 of 30 opens served from a prefetch = 76.7 %** (76.9 % counting only opens that got
a 200). 19 were already finished when the agent asked; 4 were still in flight and the agent waited
a median 2.79 s for them. A served open cost 0.000 s against 0.345 s for a direct fetch.

**Paired, prefetch − none, over all 40 questions: median −0.07 s, 21/40 favouring prefetch.**

That number is contaminated. Splitting it by whether a 429 touched the pair:

| subset | pairs | median | favouring prefetch |
|---|---|---|---|
| **no 429 anywhere** | 23 | **+0.08 s** | 10/23 |
| a 429 somewhere | 17 | −0.58 s | — |
| all 40 (the committed statistic) | 40 | −0.07 s | 21/40 |

The clean subset is the honest read: **no saving at all, slightly negative, 10 of 23.** The
committed −0.07 s is produced entirely by backoff noise in the contaminated pairs. The subset
split is post-hoc and is labelled as such; the committed statistic stays the headline.

**Position effect:** median position 1 16.94 s, position 2 17.60 s, difference **+0.65 s** —
second-position episodes were *slower*, not faster. The paired difference when prefetch ran first
was −0.22 s and when it ran second +0.94 s, consistent with position mattering more than
condition. Randomizing order was necessary and is doing real work here.

**Request overhead:** 150 → 365 requests, **+215, a factor of 2.43**, excluding the 23
verification fetches. 129 prefetches were launched; **0 were cancelled before starting** and 106
were abandoned after starting or finishing.

## Why cancel-on-mismatch bought nothing

The pool has three workers and the top-3 titles are dispatched the instant a search returns, so
by the time the agent issues its next call every prefetch has already started. Cancellation
reclaimed **0 of 129** fetches.

This is the mirror image of the coding experiment's cancel-on-mismatch result. There, cancelling
worked because the wrong guess was a 48-second test suite that could be killed mid-flight. Here
the wasted work is a 0.3-second HTTP request that is over before anyone can tell it was wrong.
Cancellation helps exactly in proportion to how long the wrong work runs.

## What this says about the domain

This domain was chosen because it removes the two obstacles the coding experiments ran into:
fetches are read-only by nature, and the title is a verbatim string from the preceding search, so
exact-argument matching cannot break. Both obstacles were indeed removed — **76.7 % hit rate, no
correctness divergence (EM 0.325 vs 0.300, F1 0.381 vs 0.380 — a one-question difference)**.

It still did not pay, for the reason the coding model predicted: **the hidden work is too small a
share of task time.** Fetching is ~7 % of an episode, a prefetched open saves ~0.35 s out of
~17 s, and 12 of 40 questions never open a page at all because the agent answers from search
snippets. A 76.7 % hit rate on 2 % of the clock is still 2 % of the clock.

## Limitations

- **The timing result is contaminated by rate limiting and should not be quoted as a measurement
  of prefetching.** The hit rate, the request overhead and the correctness agreement are robust to
  it; the paired median is not.
- 40 questions, 59 opens, one machine, one model, one network, one afternoon.
- Correctness is low in absolute terms (EM 0.325) and these are hard multi-hop questions answered
  by an 8B model capped at 15 calls. The experiment asks whether prefetching changes latency, not
  whether the agent is good.
- "Cancellation" never cancelled anything in flight; it only discards results. Stated in the plan
  before running.
- Machine-generated and unvalidated; no human has checked any answer or any episode.

## If this is taken further

Slow down first: one request at a time, a second or more between them, and a real contact address
in the User-Agent so Wikimedia can identify the client. At that rate the fetch times being
measured would be clean, but the episodes would also take longer, which pushes the fetch share of
task time *down* and makes the thing being chased smaller still.
