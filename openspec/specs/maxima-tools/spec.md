# maxima-tools Specification

## Purpose
The MCP tools that give Manicule's assistant Maxima: evaluating cells,
searching documentation and listing packages; their arguments, results and
errors; and how state carries between cells.

## Requirements

### Requirement: Evaluating cells
The service SHALL offer `maxima_evaluate`, taking `cells`, a list of 1 to 200
cells each with an `id` (unique within the call) and `code` (at most 64 KB
in all). It SHALL run the cells in order in a session that starts clean, and
return the last cell's result: its `id`, `text`, `latex`, any plot, and
`error` if it failed. If an earlier cell fails, the result SHALL be that
cell's error, with its `id`, and later cells SHALL NOT run. Each call SHALL
see only its own cells' state.

#### Scenario: State from earlier cells
- **WHEN** a client calls `maxima_evaluate` with cells `a` (`f(x) := x^2$`) and `b` (`integrate(f(x), x, 0, 1);`)
- **THEN** the result is for `b`, with text `1/3` and LaTeX `\frac{1}{3}`

#### Scenario: No state between calls
- **WHEN** one call runs `x: 5$` and a later call runs only `x;`
- **THEN** the later result is `x`

#### Scenario: An earlier cell fails
- **WHEN** cells `a` (`1/0;`) and `b` (`2;`) are evaluated
- **THEN** the result is the division-by-zero error for `a`, and `b` doesn't run

#### Scenario: Labels follow cell order
- **WHEN** cells `a` (`10;`), `b` (`5;`) and `c` (`%o1 + %;`) are evaluated
- **THEN** the result for `c` is `15`

### Requirement: Appending a cell is cheap
A call whose cells extend those of a recent call, with the same IDs and code,
SHALL run only the new cells, in a session kept from the earlier call, and
give the same result as running them all.

#### Scenario: Working down a note
- **WHEN** a client evaluates cells `a` and `b`, then `a`, `b` and `c` with the same code
- **THEN** the second call runs only `c`, and its result equals that of a fresh session running all three

### Requirement: Plots
A cell that draws with `plot2d` SHALL return the plot as SVG, and one that
draws with ax-plots' functions SHALL return Plotly JSON, in the result, up
to 2 MB; a larger plot SHALL be refused with an error saying so.

#### Scenario: plot2d
- **WHEN** a cell runs `plot2d(sin(x), [x, 0, 6])$`
- **THEN** the result carries an SVG document

#### Scenario: ax-plots
- **WHEN** a cell runs `ax_draw2d(explicit(sin(x), x, 0, 6))$`
- **THEN** the result carries Plotly JSON

### Requirement: Limits
A cell SHALL be stopped after 60 seconds and reported as timed out, and the
session discarded. A call SHALL be stopped after 90 seconds in all.

#### Scenario: A cell that runs too long
- **WHEN** a cell is still running after 60 seconds
- **THEN** the result is a timeout for that cell, and the next call succeeds normally

### Requirement: Documentation
The service SHALL offer `maxima_docs`, which takes either a `query` and
returns matching functions with signatures and summaries, or a `function`
and returns its documentation. It SHALL answer without starting a Maxima
session.

#### Scenario: Searching
- **WHEN** a client calls `maxima_docs` with query "matrix inverse"
- **THEN** the results include `invert`

### Requirement: Packages
The service SHALL offer `maxima_packages`, which lists the deployment's
whitelisted packages and Maxima's share packages, each with a description,
whether it is loaded by default, and the functions it provides; with a
`query`, only those matching.

#### Scenario: Whitelisted package
- **WHEN** a client calls `maxima_packages` with query "fullsimp"
- **THEN** the result lists `fullsimp` as installed and loaded

### Requirement: Service errors
Service problems (installing, starting, failed, off) SHALL be reported as
tool errors with a `state`, as Lean's are. Errors in Maxima code SHALL be
results, not service errors.

#### Scenario: While Maxima installs
- **WHEN** a client calls `maxima_evaluate` while Maxima is installing
- **THEN** the result is a service error with state `installing`
