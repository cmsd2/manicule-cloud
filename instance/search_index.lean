/-
Writes the search index for lean_search: one JSON line per public constant
of the default imports, {"n": name, "t": its type, pretty-printed, "m": the
module that declares it}.  The
header is the REPL's, so the index holds what checks can use, and the
in-memory copy of the files is enough.
Run by build_index.py as the lean user, with the output path in
MANICULE_INDEX_OUT.
-/
module

public import Mathlib.Tactic
public import Mathlib.Analysis.SpecialFunctions.Integrals.Basic

open Lean Meta Elab Command

#eval show CommandElabM Unit from do
  let env ← getEnv
  let some out ← IO.getEnv "MANICULE_INDEX_OUT" | throwError "MANICULE_INDEX_OUT isn't set"
  let limit := ((← IO.getEnv "MANICULE_INDEX_LIMIT").bind String.toNat?).getD 0
  let keep (n : Name) : Bool :=
    !(n.isInternalDetail || isAuxRecursor env n || isNoConfusion env n || isPrivateName n)
  let names := env.constants.map₁.toList.filter fun (n, _) => keep n
  let names := if limit == 0 then names else names.take limit
  let modules := env.header.moduleNames
  let moduleOf (n : Name) : String :=
    match env.getModuleIdxFor? n with
    | some i => (modules[i.toNat]?.map Name.toString).getD ""
    | none => ""
  let h ← IO.FS.Handle.mk out .write
  let (count, failed) ← liftTermElabM do
    let mut count := 0
    let mut failed := 0
    for (n, c) in names do
      try
        let t ← ppExpr c.type
        h.putStrLn (Json.compress (Json.mkObj
          [("n", toJson n.toString), ("t", toJson (toString t)), ("m", toJson (moduleOf n))]))
        count := count + 1
      catch _ =>
        failed := failed + 1
    return (count, failed)
  IO.println s!"Indexed {count} names; {failed} types failed to print"
