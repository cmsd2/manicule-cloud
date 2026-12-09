# manicule-cloud

Cloud services for [Manicule](https://github.com/Kombuchameister/Manicule)'s
assistant: Maxima, through aximar-mcp, for computing and checking results,
and Lean 4 with Mathlib for proofs. Both are MCP servers that scale to zero,
packaged so anyone can deploy them into their own cloud account.

Status: investigation. `spikes/` holds the experiments that decide the
design; `openspec/` will hold the proposals and specs.

## Layout

- `spikes/lean-cold-start/`: how long Lean with Mathlib takes to start and
  to check code on AWS Lambda, with and without SnapStart.
