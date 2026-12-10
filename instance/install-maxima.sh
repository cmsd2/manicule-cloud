#!/bin/bash
# Install Maxima for aximar-mcp on the data volume: SBCL, Maxima and gnuplot
# from source, mxpm and aximar-mcp, the whitelisted packages, and a core
# image with them loaded.  Run as root by maxima-install.service at every
# boot; does nothing when the installation for the configured version and
# whitelist is current.  Builds into a new directory and switches
# /opt/lean/maxima/current to it only after the check passes, so a failed
# build leaves the previous installation in use.  Everything comes from
# public sources, pinned by version and SHA-256 (or commit).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
M=/opt/lean/maxima
SF=https://downloads.sourceforge.net/project
SBCL_BOOT=1.4.2 # the newest SBCL with an arm64 Linux binary
SBCL_BOOT_SHA=ddac6499f36c18ecbce9822a53ef3914c0def5276a457446a456c62999b16d36
SBCL=2.6.11
SBCL_SHA=198009fd584aa45e4a580d3f73957d50f549c4e9d98f51b08709d407ebbe634f
GNUPLOT=6.0.3
GNUPLOT_SHA=ec52e3af8c4083d4538152b3f13db47f6d29929a3f6ecec5365c834e77f251ab
MXPM=v0.9.2
MXPM_SHA=bd13506234bb24c81056e1b631718ec7a172264da2b2a052d2eb49dde7d48866
# Built from source at a pinned commit: master after cmsd2/aximar#153, for
# --stateless and evaluate_cells, until a tools release has them (and Linux
# binaries for glibc 2.34; the earlier ones need 2.39)
AXIMAR_COMMIT=73753b2da235295274b97cebf603e3c882b58be9
RUST=1.100.1
# Bump when this script's layout changes, to rebuild existing installations
FORMAT=2

maxima_sha() {
  case "$1" in
    5.50.0) echo 0bc4b5e11fe153ef20b24a3a816b668ece5378cc738fa24ca426b62fd6d8fc37 ;;
    *) return 1 ;;
  esac
}

cfg() { python3 -c "import json; m = json.load(open('/etc/manicule/config.json')).get('maxima') or {}; print($1)"; }
ENABLED=$(cfg "'on' if m.get('enabled') else 'off'")
VERSION=$(cfg "m.get('version', '')")
PACKAGES=$(cfg "' '.join(m.get('packages', []))")
read -ra PKGS <<< "$PACKAGES"
log() { echo "$(date -u +%H:%M:%S) $*"; }

if [ "$ENABLED" != on ]; then
  log "Maxima is off"
  exit 0
fi
# A new aximar commit makes a new installation, since builds can't move
ID="$VERSION-$(printf '%s' "$PACKAGES $FORMAT $AXIMAR_COMMIT" | sha256sum | cut -c1-12)"

# Remove every installation but the one in use, and the Rust toolchain
tidy() {
  local d
  for d in "$M"/*/; do
    d="${d%/}"
    case "$(basename "$d")" in "$(readlink "$M/current")" | current | rust) ;; *) rm -rf "$d" ;; esac
  done
  rm -f "$M/.failed"
}

if [ "$(readlink "$M/current" 2> /dev/null)" = "$ID" ] && [ -e "$M/$ID/.installed" ]; then
  log "Maxima $VERSION with $PACKAGES is installed"
  tidy
  exit 0
fi
if ! MAXIMA_SHA=$(maxima_sha "$VERSION"); then
  log "ERROR Maxima $VERSION has no pinned checksum in install-maxima.sh"
  exit 1
fi

B="$M/$ID"
mkdir -p "$M"
touch "$M/.installing"
rm -f "$M/.failed"
finish() {
  status=$?
  rm -f "$M/.installing"
  if [ "$status" -ne 0 ]; then
    touch "$M/.failed"
    log "ERROR installing Maxima $VERSION failed (exit $status); $(readlink "$M/current" 2> /dev/null || echo nothing) stays in use"
  fi
}
trap finish EXIT
log "Installing Maxima $VERSION with $PACKAGES into $B"
# Steps whose product exists are skipped, so a retry after a failure
# doesn't rebuild SBCL; the packages and the core are always redone
rm -rf "${B:?}/userdir" "${B:?}/home" "${B:?}/images"
mkdir -p "$B/src" "$B/home" "$B/userdir" "$B/bin" "$B/images/binary-sbcl"
cd "$B/src"
export HOME="$B/home" MAXIMA_USERDIR="$B/userdir" SBCL_HOME="$B/sbcl/lib/sbcl"
export PATH="$B/sbcl/bin:$B/maxima/bin:$B/gnuplot/bin:$B/bin:$M/rust/bin:$PATH"
JOBS=$(nproc)

step() {
  local name=$1 start=$SECONDS
  shift
  log "Step $name"
  "$@"
  log "Step $name took $((SECONDS - start)) s"
}

fetch() { # url sha256 file
  curl -fsSL --retry 3 -o "$3" "$1"
  echo "$2  $3" | sha256sum -c --quiet -
}

packages() {
  dnf install -y -q gcc gcc-c++ make zlib-devel libzstd-devel bzip2 tar git blas lapack libffi-devel > /dev/null
}

build_sbcl() {
  [ -x "$B/sbcl/bin/sbcl" ] && return
  fetch "$SF/sbcl/sbcl/$SBCL_BOOT/sbcl-$SBCL_BOOT-arm64-linux-binary.tar.bz2" "$SBCL_BOOT_SHA" boot.tar.bz2
  fetch "$SF/sbcl/sbcl/$SBCL/sbcl-$SBCL-source.tar.bz2" "$SBCL_SHA" sbcl.tar.bz2
  tar xjf boot.tar.bz2
  tar xjf sbcl.tar.bz2
  local boot="$B/src/sbcl-$SBCL_BOOT-arm64-linux"
  # --disable-debugger, not --non-interactive: the build script arrives on stdin
  (cd "sbcl-$SBCL" \
    && sh make.sh --prefix="$B/sbcl" \
      --xc-host="$boot/src/runtime/sbcl --core $boot/output/sbcl.core --disable-debugger --no-sysinit --no-userinit" \
      > "$B/src/sbcl.log" 2>&1 \
    && INSTALL_ROOT="$B/sbcl" sh install.sh > /dev/null) || { tail -20 "$B/src/sbcl.log"; return 1; }
}

build_maxima() {
  [ -x "$B/maxima/bin/maxima" ] && return
  fetch "$SF/maxima/Maxima-source/$VERSION-source/maxima-$VERSION.tar.gz" "$MAXIMA_SHA" maxima.tar.gz
  tar xzf maxima.tar.gz
  (cd "maxima-$VERSION" \
    && ./configure --prefix="$B/maxima" --enable-sbcl --with-sbcl="$B/sbcl/bin/sbcl" --disable-build-docs \
      > "$B/src/maxima-configure.log" 2>&1 \
    && make -j"$JOBS" > "$B/src/maxima.log" 2>&1 \
    && make install > /dev/null 2>&1) || { tail -20 "$B/src/maxima.log"; return 1; }
}

build_gnuplot() {
  [ -x "$B/gnuplot/bin/gnuplot" ] && return
  fetch "$SF/gnuplot/gnuplot/$GNUPLOT/gnuplot-$GNUPLOT.tar.gz" "$GNUPLOT_SHA" gnuplot.tar.gz
  tar xzf gnuplot.tar.gz
  (cd "gnuplot-$GNUPLOT" \
    && ./configure --prefix="$B/gnuplot" --without-x --without-qt --without-cairo --without-wx \
      --without-lua --without-latex --with-readline=builtin --disable-wxwidgets > "$B/src/gnuplot-configure.log" 2>&1 \
    && make -j"$JOBS" > "$B/src/gnuplot.log" 2>&1 \
    && make install > /dev/null 2>&1) || { tail -20 "$B/src/gnuplot.log"; return 1; }
}

tools() {
  fetch "https://github.com/cmsd2/maxima-mxpm/releases/download/$MXPM/mxpm-aarch64-unknown-linux-gnu.tar.gz" \
    "$MXPM_SHA" mxpm.tar.gz
  tar xzf mxpm.tar.gz -C "$B/bin" mxpm
  [ -x "$B/bin/aximar-mcp" ] && return
  # A Rust toolchain, kept between installations
  export RUSTUP_HOME="$M/rust" CARGO_HOME="$M/rust"
  if [ ! -x "$M/rust/bin/rustup" ]; then
    curl -fsSL https://sh.rustup.rs | sh -s -- -y -q --profile minimal --no-modify-path --default-toolchain "$RUST"
  fi
  "$M/rust/bin/rustup" toolchain install --profile minimal "$RUST" > /dev/null
  rm -rf aximar
  git init -q aximar
  git -C aximar fetch -q --depth 1 https://github.com/cmsd2/aximar.git "$AXIMAR_COMMIT"
  git -C aximar checkout -q FETCH_HEAD
  [ "$(git -C aximar rev-parse HEAD)" = "$AXIMAR_COMMIT" ] || { log "ERROR aximar isn't at $AXIMAR_COMMIT"; return 1; }
  (cd aximar && "$M/rust/bin/cargo" "+$RUST" build -q --release -p aximar-mcp > "$B/src/aximar.log" 2>&1) \
    || { tail -20 "$B/src/aximar.log"; return 1; }
  cp aximar/target/release/aximar-mcp "$B/bin/"
}

install_packages() {
  mxpm setup quicklisp -y > "$B/src/quicklisp.log" 2>&1 || { tail -20 "$B/src/quicklisp.log"; return 1; }
  local p
  for p in "${PKGS[@]}"; do
    log "Package $p"
    mxpm install -y "$p" > "$B/src/mxpm-$p.log" 2>&1 || { tail -20 "$B/src/mxpm-$p.log"; return 1; }
  done
}

save_core() {
  local p
  : > "$B/src/core.mac"
  for p in "${PKGS[@]}"; do
    case $p in
      maxima-core-docs) ;;
      *) printf 'if errcatch(load("%s")) = [] then print("LOAD-FAILED", "%s")$\n' "$p" "$p" >> "$B/src/core.mac" ;;
    esac
  done
  printf '(sb-ext:save-lisp-and-die "%s" :toplevel (symbol-function (quote cl-user::run)))\n' \
    "$B/images/binary-sbcl/maxima.core" > "$B/src/save.lisp"
  printf 'load("%s")$\n' "$B/src/save.lisp" >> "$B/src/core.mac"
  maxima --very-quiet -b "$B/src/core.mac" > "$B/src/core.log" 2>&1 || true
  # Maxima echoes each batch line, so match only what print() wrote
  if grep -q '^LOAD-FAILED' "$B/src/core.log" || [ ! -s "$B/images/binary-sbcl/maxima.core" ]; then
    grep -A3 '^LOAD-FAILED' "$B/src/core.log" || tail -20 "$B/src/core.log"
    return 1
  fi
  # Maxima 5.50's launcher ignores MAXIMA_IMAGESDIR: a copy with the core's path
  sed "s|\"\$maxima_image_base.core\"|$B/images/binary-sbcl/maxima.core|" "$B/maxima/bin/maxima" > "$B/bin/maxima-core"
  chmod 755 "$B/bin/maxima-core"
  grep -q "$B/images" "$B/bin/maxima-core"
}

precompile() {
  # Share packages with Lisp sources compile them on first load, into
  # MAXIMA_OBJDIR.  Compile them all now, one at a time, so the service
  # (whose object directory is this read-only one) never compiles: no
  # first-use delay (lapack took 33 s) and no two sessions writing one file.
  local share d n failed=()
  share=$(ls -d "$B"/maxima/share/maxima/*/share)
  mkdir -p "$B/objdir"
  for d in "$share"/*/ "$share"/*/*/; do
    n=$(basename "$d")
    ls "$d"*.lisp > /dev/null 2>&1 || continue
    [ -e "$d$n.mac" ] || [ -e "$d$n.lisp" ] || continue
    env -i PATH="$B/bin:$B/gnuplot/bin:/usr/bin:/bin" HOME="$B/home" MAXIMA_USERDIR="$B/userdir" \
      SBCL_HOME="$B/sbcl/lib/sbcl" MAXIMA_OBJDIR="$B/objdir" timeout 300 "$B/bin/maxima-core" --very-quiet \
      --batch-string="if errcatch(load(\"$n\")) = [] then print(\"PRELOAD-FAILED\")\$" > "$B/src/precompile-$n.log" 2>&1 || true
    grep -q '^PRELOAD-FAILED' "$B/src/precompile-$n.log" && failed+=("$n")
  done
  log "Compiled the share packages: $(find "$B/objdir" -name '*.fasl' | wc -l) files; not loadable by name: ${failed[*]:-none}"
}

check() {
  chmod -R a+rX "$B"
  bash "$HERE/check-maxima.sh" "$B" "${PKGS[@]}"
}

switch() {
  ln -sfn "$ID" "$M/current.new"
  mv -T "$M/current.new" "$M/current"
  touch "$B/.installed"
  rm -rf "$B/src"
  tidy
  systemctl restart maxima-server.service || true
}

step packages packages
step sbcl build_sbcl
step maxima build_maxima
step gnuplot build_gnuplot
step tools tools
step install-packages install_packages
step core save_core
step precompile precompile
step check check
step switch switch
log "Installed Maxima $VERSION with $PACKAGES: $(du -sh "$B" | cut -f1)"
