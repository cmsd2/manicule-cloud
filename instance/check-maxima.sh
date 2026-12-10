#!/bin/bash
# Check a Maxima installation before it goes into use: as the maxima user,
# with the server's environment, a Maxima started from the core image
# evaluates 1+1, loads each whitelisted package without error, and passes
# a probe for the packages that have one.
#
#   check-maxima.sh <installation directory> <package>...
set -euo pipefail
B=$1
shift

probe() {
  case "$1" in
    fullsimp) echo 'print("PROBE", "fullsimp", is(fullsimp(sin(x)^2 + cos(x)^2) = 1))$' ;;
    *) ;;
  esac
}

# jacobian autoloads linearalgebra, whose Lisp must already be compiled:
# the object directory is read-only, as for the service
script='print("PROBE", "arithmetic", is(1 + 1 = 2))$ print("PROBE", "linearalgebra", is(jacobian([x*y], [x, y]) = matrix([y, x])))$'
expected=2
for p in "$@"; do
  [ "$p" = maxima-core-docs ] && continue
  script="$script print(\"PROBE\", \"load-$p\", is(errcatch(load(\"$p\")) # []))\$"
  expected=$((expected + 1))
  if [ -n "$(probe "$p")" ]; then
    script="$script $(probe "$p")"
    expected=$((expected + 1))
  fi
done

out=$(runuser -u maxima -- env -i PATH="$B/bin:$B/gnuplot/bin:/usr/bin:/bin" HOME=/tmp \
  MAXIMA_USERDIR="$B/userdir" SBCL_HOME="$B/sbcl/lib/sbcl" MAXIMA_OBJDIR="$B/objdir" \
  timeout 120 "$B/bin/maxima-core" --very-quiet --batch-string="$script" 2>&1) || true
passed=$(echo "$out" | grep -cE '^PROBE .* true[[:space:]]*$' || true)
echo "$out" | grep '^PROBE' || true
if [ "$passed" -ne "$expected" ]; then
  echo "ERROR the Maxima check passed $passed of $expected probes"
  echo "$out" | tail -20
  exit 1
fi
echo "The Maxima check passed all $expected probes"
