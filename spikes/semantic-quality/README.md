# Spike: how well do OpenAI embeddings find Mathlib lemmas?

Task 2.1 of the `semantic-search` change: before building the embedding job,
embed every constant in `lean_search`'s index and check whether 20 queries
find hand-picked answers in the top 10. The threshold was 14 of 20.

Run on the development deployment on 2026-12-09, as root on the instance,
with the key read from the SecureString parameter through the instance's
role. `embed_test.py` embeds each constant as `"<name split into words>:
<statement>"` with text-embedding-3-small at 512 dimensions, keyed as the
design says, into `/opt/lean/search/spike-vectors.db`, then searches by
brute-force cosine with numpy.

## Answer

Queries in plain English miss: 8 of 20. The same questions written as
Lean-style statements pass: 16 of 20, 11 of them in the top three. The model
matches words more than mathematics, and Mathlib's statements are formal, so
a query shaped like a statement lands near the right lemma. Manicule's
prover is an LLM and can write such a query, so semantic search is worth
building with that contract.

## Embedding

| | |
|---|---|
| Constants | 267,110 |
| Tokens | 19.3M (about 72 per constant) |
| Cost | $0.39 at $0.02 per 1M (synchronous endpoint) |
| Time | 754 s, 1,000 inputs per request |
| Storage | float16, 1 KB per constant, about 270 MB |
| Search | about 30 ms per query, brute force over all constants |

## Results

`queries.json` holds the plain-English questions, `queries-formal.json` the
same questions as statements, with the same answer sets.

| Question | English | Statement |
|---|---|---|
| square root of two is irrational | 1 | 1 (`Irrational √2`) |
| infinitely many primes | 2 | 3 |
| prime divides a product | miss | 1 |
| finite geometric sum | miss | 3 |
| derivative of sine | 10 (`Complex.deriv_sin` first) | 1 |
| triangle inequality, absolute value | miss | 4 |
| squares are nonnegative | miss (`Int.sq_nonneg` first) | miss |
| AM-GM for two numbers | 2 | miss |
| intermediate value theorem | miss (interval integrals) | 2 |
| exp of a sum | miss | 1 |
| log of a product | miss | 1 |
| fundamental theorem of calculus | miss | miss |
| gcd divides the first | miss | 8 |
| Bézout | miss | 1 |
| prime factor of n ≠ 1 | miss | 1 |
| binomial theorem | 3 | 2 |
| sin² + cos² = 1 | 2 (`Complex` first) | 3 |
| 1/n → 0 | miss | miss |
| π is positive | 1 | 1 |
| maximum on a compact set | 10 | 1 |
| **Found in the top 10** | **8** | **16** |

Some English misses are near misses: the right lemma in another namespace
(`Complex.deriv_sin`, `Int.sq_nonneg`), which the answer sets didn't accept.
Most are not: "intermediate value theorem" ranked interval-integral lemmas,
on the word "interval".

The default imports have no lemma bounding π below by 3, so that question
became "π is positive".

## Implications for the design

- `query` should be a Lean-style statement, and `docs/api.md` should say so
  with examples: the client writes `Real.exp (x + y) = Real.exp x *
  Real.exp y`, not "exponential of a sum".
- Merging with name hits still helps: two of the statement misses (`sq_nonneg`,
  `two_mul_le_add_sq`) are easy name searches.
- The vectors in `spike-vectors.db` use the design's keys and can seed the
  real index, saving the $0.39.
- Informal descriptions (as LeanSearch generates) would likely lift English
  queries; that stays a non-goal until a client needs English.
