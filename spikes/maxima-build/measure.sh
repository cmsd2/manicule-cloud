#!/bin/bash
# Spike measurements, after build.sh.  Run as root: creates an
# unprivileged user with no network (the same rule as the lean user) and
# runs everything as that user.
set -uo pipefail

B=/opt/maxima-spike
U=maxima-spike
id "$U" >/dev/null 2>&1 || useradd --system --no-create-home --shell /sbin/nologin "$U"
iptables -C OUTPUT -m owner --uid-owner "$U" -m conntrack --ctstate NEW -j REJECT 2>/dev/null ||
  iptables -A OUTPUT -m owner --uid-owner "$U" -m conntrack --ctstate NEW -j REJECT

# Maxima 5.50's launcher ignores MAXIMA_IMAGESDIR, so use a copy of it
# with the core's path replaced.
sed "s|\"\$maxima_image_base.core\"|$B/images/binary-sbcl/maxima.core|" "$B/maxima/bin/maxima" >"$B/bin/maxima-fast"
chmod 755 "$B/bin/maxima-fast"
echo "maxima-fast uses the custom core: $(grep -c "$B/images" "$B/bin/maxima-fast") line(s)"

as_user() {
  runuser -u "$U" -- env -i PATH="$B/bin:$B/maxima/bin:$B/gnuplot/bin:$B/sbcl/bin:/usr/bin:/bin" \
    HOME=/tmp MAXIMA_USERDIR="$B/userdir" SBCL_HOME="$B/sbcl/lib/sbcl" "$@"
}

timed() {
  local label=$1 start
  shift
  start=$EPOCHREALTIME
  out=$("$@" 2>&1)
  awk -v a="$start" -v b="$EPOCHREALTIME" -v n="$label" 'BEGIN { printf "TIME %-28s %.2f s\n", n, b - a }'
  echo "$out" | tail -3 | sed 's/^/    /'
}

echo "== startup, three runs each (page cache warm after the first)"
for i in 1 2 3; do timed "stock core 1+1 #$i" as_user maxima --very-quiet --batch-string='1+1;'; done
for i in 1 2 3; do timed "custom core 1+1 #$i" as_user maxima-fast --very-quiet --batch-string='1+1;'; done
ls -la "$B/maxima/lib/maxima/"*/binary-sbcl/maxima.core "$B/images/binary-sbcl/maxima.core"

CHECK='length(functions);
np_to_list(np_arange(5));
pgrp_order(pgrp([[2,3,4,1],[4,3,2,1]]));
fullsimp(sin(x)^2+cos(x)^2);'
LOADS='load("numerics")$ load("permutations")$ load("dataframes")$ load("fullsimp")$ load("polyfit")$ load("ax-plots")$'

echo "== packages: loading in the stock core, against preloaded in the custom core"
timed "stock core, load all" as_user maxima --very-quiet --batch-string="$LOADS $CHECK"
timed "custom core, preloaded" as_user maxima-fast --very-quiet --batch-string="$CHECK"

echo "== plots"
timed "plot2d svg via gnuplot" as_user maxima-fast --very-quiet --batch-string='plot2d(sin(x),[x,0,6],[svg_file,"/tmp/spike.svg"])$ printfile("/tmp/spike.svg")$'
ls -la /tmp/spike.svg 2>/dev/null

echo "== memory: one idle session"
as_user maxima-fast --very-quiet --batch-string='1+1; :lisp (sleep 4)' >/dev/null 2>&1 &
sleep 3
ps -o rss=,args= -u "$U" | awk '{printf "RSS %d MB  %s\n", $1/1024, substr($0, index($0,$2), 60)}'
wait

echo "== isolation: no network from Maxima"
timed "system(curl)" as_user maxima-fast --very-quiet --batch-string='system("curl -sS -m 5 https://example.com >/dev/null; echo exit=$?")$'
timed ":lisp socket" as_user maxima-fast --very-quiet --batch-string=':lisp (handler-case (progn (require :sb-bsd-sockets) (let ((s (make-instance (find-symbol "INET-SOCKET" "SB-BSD-SOCKETS") :type :stream :protocol :tcp))) (funcall (find-symbol "SOCKET-CONNECT" "SB-BSD-SOCKETS") s #(93 184 215 14) 80) (print :connected))) (error (e) (print (type-of e))))'

echo "== aximar-mcp over stdio, custom core"
cat >/tmp/spike_mcp.py <<'PY'
import json, subprocess, sys, time

proc = subprocess.Popen(["aximar-mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
n = 0
def call(method, params=None, notify=False):
    global n
    msg = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        msg["params"] = params
    if not notify:
        n += 1
        msg["id"] = n
    proc.stdin.write(json.dumps(msg) + "\n"); proc.stdin.flush()
    if notify:
        return None
    while True:
        reply = json.loads(proc.stdout.readline())
        if reply.get("id") == n:
            return reply
def tool(name, args):
    t = time.time()
    r = call("tools/call", {"name": name, "arguments": args})
    dt = time.time() - t
    content = r.get("result", {}).get("content") or [{"text": json.dumps(r.get("error"))}]
    text = content[0].get("text", "")
    print(f"TIME {name}({json.dumps(args)[:50]}) {dt:.2f} s, {len(text)} bytes: {text[:160]!r}")
t = time.time()
call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "spike", "version": "0"}})
call("notifications/initialized", notify=True)
print(f"TIME initialize {time.time()-t:.2f} s")
tools = call("tools/list", {})["result"]["tools"]
print("tools:", " ".join(sorted(x["name"] for x in tools)))
tool("evaluate_expression", {"expression": "1+1;"})
tool("evaluate_expression", {"expression": "integrate(sin(x)^2, x);"})
tool("evaluate_expression", {"expression": "fullsimp(sin(x)^2+cos(x)^2);"})
tool("evaluate_expression", {"expression": "plot2d(sin(x), [x, 0, 6])$"})
tool("evaluate_expression", {"expression": "ax_draw2d(explicit(sin(x), x, 0, 6))$"})
tool("search_functions", {"query": "integrate"})
proc.terminate()
PY
chmod 644 /tmp/spike_mcp.py
as_user AXIMAR_MAXIMA_PATH="$B/bin/maxima-fast" python3 /tmp/spike_mcp.py 2>&1 | cut -c1-300
echo "MEASURE DONE"
