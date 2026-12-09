#!/bin/bash
# Spike: build SBCL, Maxima and gnuplot from source on the Lean instance
# (Amazon Linux 2023, arm64), install a whitelist of packages with mxpm,
# and save a Maxima core image with them loaded.  Run as root; prints
# "STEP <name> <seconds>" for each step.  Everything goes under $B on the
# data volume, apart from the dnf packages.
#
#   ACTIVITY_PARAM=<ssm name> bash build.sh
set -euo pipefail

B=/opt/maxima-spike
SBCL_BOOT=1.4.2        # the newest SBCL with an arm64 Linux binary
SBCL=2.6.11
MAXIMA=5.50.0
GNUPLOT=6.0.3
MXPM=v0.9.2
AXIMAR_TOOLS=tools-v0.6.2
PACKAGES="maxima-core-docs ax-plots fullsimp polyfit numerics permutations dataframes"
SF=https://downloads.sourceforge.net/project
JOBS=$(nproc)

mkdir -p "$B/src" "$B/home" "$B/userdir"
cd "$B/src"
export HOME="$B/home"
export MAXIMA_USERDIR="$B/userdir"
export PATH="$B/sbcl/bin:$B/maxima/bin:$B/gnuplot/bin:$B/bin:$PATH"
export SBCL_HOME="$B/sbcl/lib/sbcl"

step() {
  local name=$1 start
  shift
  start=$EPOCHREALTIME
  echo "$(date -u +%H:%M:%S) START $name"
  "$@"
  awk -v a="$start" -v b="$EPOCHREALTIME" -v n="$name" 'BEGIN { printf "STEP %s %.1f\n", n, b - a }'
}

# Keep the instance from stopping while the spike runs: the idle timer
# is stopped by the caller, and this keeps the reaper away.
if [ -n "${ACTIVITY_PARAM:-}" ]; then
  # shellcheck disable=SC1091
  . /etc/manicule/bootstrap.env
  (while true; do
    aws ssm put-parameter --region "$REGION" --name "$ACTIVITY_PARAM" --type String \
      --value "$(date +%s)" --overwrite >/dev/null 2>&1 || true
    sleep 300
  done) &
  HEARTBEAT=$!
  trap 'kill $HEARTBEAT 2>/dev/null || true' EXIT
fi

fetch() { curl -fsSL --retry 3 -o "$2" "$1"; }

packages() {
  dnf install -y -q gcc gcc-c++ make zlib-devel libzstd-devel bzip2 tar git \
    blas lapack libffi-devel >/dev/null
}

build_sbcl() {
  [ -x "$B/sbcl/bin/sbcl" ] && { command sbcl --version; return; }
  fetch "$SF/sbcl/sbcl/$SBCL_BOOT/sbcl-$SBCL_BOOT-arm64-linux-binary.tar.bz2" boot.tar.bz2
  tar xjf boot.tar.bz2
  fetch "$SF/sbcl/sbcl/$SBCL/sbcl-$SBCL-source.tar.bz2" sbcl.tar.bz2
  tar xjf sbcl.tar.bz2
  local boot
  boot="$B/src/sbcl-$SBCL_BOOT-arm64-linux"
  (cd "sbcl-$SBCL" &&
    SBCL_HOME="$boot/contrib" sh make.sh --prefix="$B/sbcl" \
      --xc-host="$boot/src/runtime/sbcl --core $boot/output/sbcl.core --disable-debugger --no-sysinit --no-userinit" \
      >"$B/src/sbcl-build.log" 2>&1 &&
    INSTALL_ROOT="$B/sbcl" sh install.sh >/dev/null)
  command sbcl --version
}

build_maxima() {
  [ -x "$B/maxima/bin/maxima" ] && { command maxima --version; return; }
  fetch "$SF/maxima/Maxima-source/$MAXIMA-source/maxima-$MAXIMA.tar.gz" maxima.tar.gz
  tar xzf maxima.tar.gz
  (cd "maxima-$MAXIMA" &&
    ./configure --prefix="$B/maxima" --enable-sbcl --with-sbcl="$B/sbcl/bin/sbcl" --disable-build-docs >"$B/src/maxima-configure.log" 2>&1 &&
    make -j"$JOBS" >"$B/src/maxima-build.log" 2>&1 &&
    make install >/dev/null 2>&1)
  command maxima --version
}

build_gnuplot() {
  [ -x "$B/gnuplot/bin/gnuplot" ] && { command gnuplot --version; return; }
  fetch "$SF/gnuplot/gnuplot/$GNUPLOT/gnuplot-$GNUPLOT.tar.gz" gnuplot.tar.gz
  tar xzf gnuplot.tar.gz
  (cd "gnuplot-$GNUPLOT" &&
    ./configure --prefix="$B/gnuplot" --without-x --without-qt --without-cairo --without-wx \
      --without-lua --without-latex --with-readline=builtin --disable-wxwidgets >"$B/src/gnuplot-configure.log" 2>&1 &&
    make -j"$JOBS" >"$B/src/gnuplot-build.log" 2>&1 &&
    make install >/dev/null 2>&1)
  command gnuplot --version
}

tools() {
  [ -x "$B/bin/mxpm" ] && { mxpm --version; return; }
  mkdir -p "$B/bin"
  fetch "https://github.com/cmsd2/maxima-mxpm/releases/download/$MXPM/mxpm-aarch64-unknown-linux-gnu.tar.gz" mxpm.tar.gz
  fetch "https://github.com/cmsd2/aximar/releases/download/$AXIMAR_TOOLS/aximar-tools-aarch64-unknown-linux-gnu.tar.gz" aximar.tar.gz
  mkdir -p mxpm-x aximar-x
  tar xzf mxpm.tar.gz -C mxpm-x
  tar xzf aximar.tar.gz -C aximar-x
  find mxpm-x aximar-x -type f -perm -u+x -exec cp {} "$B/bin/" \;
  ls "$B/bin"
  mxpm --version
}

aximar_from_source() {
  # The release binary needs glibc 2.39; Amazon Linux 2023 has 2.34.
  aximar-mcp --help >/dev/null 2>&1 && return
  export RUSTUP_HOME="$B/rust" CARGO_HOME="$B/rust"
  [ -x "$B/rust/bin/cargo" ] || curl -fsSL https://sh.rustup.rs | sh -s -- -y -q --profile minimal --no-modify-path
  [ -d aximar ] || git clone -q --depth 1 --branch "$AXIMAR_TOOLS" https://github.com/cmsd2/aximar.git
  (cd aximar && "$B/rust/bin/cargo" build -q --release -p aximar-mcp >"$B/src/aximar-build.log" 2>&1) ||
    { tail -30 "$B/src/aximar-build.log"; return 1; }
  cp aximar/target/release/aximar-mcp "$B/bin/"
  aximar-mcp --help | head -2
}

quicklisp() {
  mxpm setup quicklisp -y
}

install_packages() {
  local p
  for p in $PACKAGES; do
    step "mxpm-$p" mxpm install -y "$p"
  done
  mxpm list
}

core() {
  # Load every whitelisted package, then save a core in a copy of
  # Maxima's image directory, so the stock launcher can run it with
  # MAXIMA_IMAGESDIR pointing there.
  local version imagesdir loads p
  version=$(command maxima --version | awk '{print $2}')
  imagesdir="$B/maxima/lib/maxima/$version"
  mkdir -p "$B/images/binary-sbcl"
  loads=""
  for p in $PACKAGES; do
    case $p in maxima-core-docs) ;; *) loads="$loads load(\"$p\")\$" ;; esac
  done
  cat >"$B/src/save.lisp" <<EOF2
(sb-ext:save-lisp-and-die "$B/images/binary-sbcl/maxima.core" :toplevel (symbol-function 'cl-user::run))
EOF2
  printf '%s\nload("%s")$\n' "$loads" "$B/src/save.lisp" >"$B/src/core.mac"
  command maxima --very-quiet -b "$B/src/core.mac" >"$B/src/core.log" 2>&1 || true
  [ -s "$B/images/binary-sbcl/maxima.core" ] || { tail -30 "$B/src/core.log"; return 1; }
  ls -la "$imagesdir/binary-sbcl" "$B/images/binary-sbcl"
}

sizes() {
  du -sh "$B/sbcl" "$B/maxima" "$B/gnuplot" "$B/bin" "$B/home" "$B/userdir" "$B/images" "$B/src" 2>/dev/null
}

chmod_all() {
  chmod -R a+rX "$B/sbcl" "$B/maxima" "$B/gnuplot" "$B/bin" "$B/home" "$B/userdir" "$B/images"
}

step packages packages
step sbcl build_sbcl
step maxima build_maxima
step gnuplot build_gnuplot
step tools tools
step aximar aximar_from_source
step quicklisp quicklisp
step install-packages install_packages
step core core
chmod_all
sizes
echo "BUILD DONE"
