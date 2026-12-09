# lean-checking Specification

## Purpose
What the Lean tools check and report: compiling Lean code against Mathlib,
and verifying that a proof proves a given statement using only Lean's
standard axioms, so an assistant can confirm a result before showing it.

## Requirements

### Requirement: Default imports
Every check SHALL run against a fixed set of default imports covering
Mathlib's tactics and common analysis: `Mathlib.Tactic` and
`Mathlib.Analysis.SpecialFunctions.Integrals.Basic`, imported publicly into a
module. A check given `full_mathlib: true` SHALL instead run against all of
Mathlib; the first such check after a start MAY take minutes. Code SHALL NOT
contain its own `import` or `module` lines; such code fails with an error
saying imports are fixed.

#### Scenario: Default imports suffice
- **WHEN** `lean_check` is given `example (x : ℝ) : Real.sin x ^ 2 + Real.cos x ^ 2 = 1 := Real.sin_sq_add_cos_sq x`
- **THEN** the result reports success with no errors

#### Scenario: Code with an import line
- **WHEN** `lean_check` is given code containing `import Mathlib.Data.Nat.Basic`
- **THEN** the result reports failure with an error saying imports are fixed

### Requirement: Independent checks
Each check SHALL start from the same environment, containing only the
imports: nothing a previous check declared SHALL be visible to the next.

#### Scenario: Earlier declarations are not visible
- **WHEN** one check declares `def f := 1` and a later check uses `f`
- **THEN** the later check fails with an unknown identifier error

### Requirement: Checking code
`lean_check` SHALL take Lean code and return whether it compiled without
errors, each message Lean reported (its severity, line, column and text,
with lines counted from the first line of the code given), the goals left at
each `sorry`, and how long the check took. Lean errors in the code SHALL be
reported in the tool's result, not as protocol errors.

#### Scenario: A false claim
- **WHEN** `lean_check` is given `example : (2 : ℕ) + 2 = 5 := by norm_num`
- **THEN** the result reports failure with an error message on line 1

#### Scenario: A sorry
- **WHEN** `lean_check` is given a theorem proved by `sorry`
- **THEN** the result reports success with a warning, and lists the goal left at the `sorry`

### Requirement: Verifying a proof
`lean_verify` SHALL take a statement (a Lean proposition) and a proof (a Lean
term or a tactic block), and SHALL report the statement verified only when
all of these hold:

- the theorem `statement` proved by `proof` compiles without errors;
- the proved theorem's type is the statement as given;
- the proof uses no `sorry`;
- the theorem depends on no axioms beyond `propext`, `Classical.choice` and
  `Quot.sound` (so `native_decide` and new axioms fail);
- the proof declares nothing else: no axioms, definitions or theorems
  besides the one being verified.

The result SHALL say which condition failed, and SHALL list the axioms the
theorem depends on.

#### Scenario: A correct proof
- **WHEN** `lean_verify` is given the statement `∀ a b : ℕ, a + b = b + a` and the proof `by intro a b; omega`
- **THEN** the result reports verified, with axioms drawn only from the standard three

#### Scenario: A sorry
- **WHEN** `lean_verify` is given a proof containing `sorry`
- **THEN** the result reports not verified because the proof is incomplete

#### Scenario: A non-standard axiom
- **WHEN** `lean_verify` is given a proof that uses `native_decide`
- **THEN** the result reports not verified, naming the axiom outside the standard three

#### Scenario: A proof that smuggles in a declaration
- **WHEN** the proof text ends the tactic block and declares an `axiom` or another theorem after it
- **THEN** the result reports not verified because the proof declares something besides the theorem

#### Scenario: A proof of a different statement
- **WHEN** the proof proves a different proposition from the statement
- **THEN** the result reports not verified, with Lean's type mismatch error

### Requirement: Limits
A check SHALL be stopped after 60 seconds and reported as timed out, and the
service SHALL accept the next check normally afterwards. Code longer than
64 KB SHALL be rejected. A result's messages SHALL be cut to 64 KB in total,
saying so when they are.

#### Scenario: A check that runs too long
- **WHEN** a check is still running after 60 seconds
- **THEN** the result reports a timeout, and a check sent next succeeds if its code is correct

### Requirement: Searching names
The service SHALL offer a `lean_search` tool that finds names in the default
imports. A request SHALL hold 1 to 10 queries, each 1 to 4 fragments of
letters, digits, `_`, `.` and `'`, and an optional limit from 1 to 100
(default 25). A name SHALL match a query when it contains every fragment as
a substring, ignoring case. The result SHALL hold one list per query, in
order, of at most `limit` entries `name : statement`, shortest names first,
with each statement on one line and cut at 400 characters. The index SHALL
cover the public constants of the default imports at the installed version,
SHALL be built after each installation, and searching SHALL NOT wait for a
running check. While the index is being built, a search SHALL report the
`indexing` state.

#### Scenario: Finding a lemma by its name's parts
- **WHEN** a client searches for `["int", "even", "pow"]`
- **THEN** the first list includes `Int.even_pow` with its statement

#### Scenario: Several queries at once
- **WHEN** a client searches for `["irrational", "sqrt", "two"]` and `["dvd_of_dvd_pow"]`
- **THEN** the first list includes `irrational_sqrt_two` and the second `Nat.Prime.dvd_of_dvd_pow`

#### Scenario: Searching during a check
- **WHEN** a client searches while a check is running
- **THEN** the search answers without waiting for the check

#### Scenario: Before the index exists
- **WHEN** a client searches while the index is being built after an installation
- **THEN** the result is a service error with the `indexing` state
