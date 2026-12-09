# Lean 4 with a pre-built Mathlib and the Lean REPL, on Lambda's Python
# base image (Amazon Linux 2023, arm64).  Python runs the handler; Lean
# runs as its child process.
FROM public.ecr.aws/lambda/python:3.13-arm64

RUN dnf install -y git tar gzip xz findutils && dnf clean all

ENV ELAN_HOME=/opt/elan
ENV PATH=/opt/elan/bin:$PATH
WORKDIR /opt/lean

COPY lean/lean-toolchain lean/lakefile.toml ./
RUN curl -sSfL https://raw.githubusercontent.com/leanprover/elan/master/elan-init.sh \
      | sh -s -- -y --no-modify-path --default-toolchain "$(cat lean-toolchain)"

# Resolve the packages, fetch Mathlib's pre-built .olean files rather than
# building Mathlib, and build the REPL.  Then record what the handler needs
# at run time: the module search path and the toolchain's directory, which
# the REPL finds Lean's core library from (LEAN_SYSROOT).  Lambda's file
# system is read-only, so the handler runs the REPL binary directly rather
# than through lake.
#
# Then delete what only compiling or Lake needs: the downloaded archives,
# git histories, generated C and objects (build/ir), static libraries,
# LLVM, the toolchain's executables and shared library (the REPL binary
# is statically linked, and LEAN_SYSROOT replaces running lean), Mathlib's
# cache tool, and .c, .ilean, .hash and .trace files.  Checking proofs needs the
# .olean, .olean.private, .olean.server and .ir files, and the REPL binary,
# which is statically linked.  All in one step, so nothing deleted reaches
# a layer: Lambda allows 10 GB uncompressed.
RUN lake update && lake exe cache get && lake build repl \
 && lake env printenv LEAN_PATH > lean_path \
 && dirname "$(dirname "$(elan which lean)")" > toolchain_dir \
 && rm -rf /root/.cache .lake/packages/*/.git .lake/packages/*/.lake/build/ir \
 && T="$(cat toolchain_dir)" \
 && rm -rf "$T"/bin "$T"/lib/libLLVM* "$T"/lib/libclang* "$T"/lib/lean/libleanshared.so \
      .lake/packages/mathlib/.lake/build/bin \
 && find /opt/lean/.lake "$T" -type f \
      \( -name '*.c' -o -name '*.a' -o -name '*.ilean' -o -name '*.hash' -o -name '*.trace' \) -delete \
 && chmod -R a+rX /opt/elan /opt/lean

COPY app.py ec2/server.py ec2/boot_measure.py ${LAMBDA_TASK_ROOT}/
CMD ["app.handler"]
