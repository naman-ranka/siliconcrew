# Pinned CVDP open-source simulation image, built from source.
#
# Mirrors NVIDIA's upstream `docker/Dockerfile.sim` (cvdp_benchmark v1.2.0, the recipe for
# `nvidia/cvdp-sim:v1.0.0`): Ubuntu 24.04 + Icarus Verilog v13_0 + Yosys yosys-0.40 +
# Verilator v5.038 + cocotb 2.0.1 / pytest 8.3.2 from a hash-locked requirements file.
#
# Differences from upstream, all of them about *how* sources are fetched, not *what* is built:
#   * Tool sources come from the build context (`src/`, filled by `fetch_sources.sh` at pinned tags and
#     verified commit SHAs) instead of `git clone` inside the build, so the build works behind an
#     egress proxy and every input is checked against `sources.lock`.
#   * Python deps install offline with `pip --require-hashes` from wheels fetched on the host, instead
#     of `uv` (same lockfile, minus the one git-pinned package, which is built from its checkout at the
#     pinned commit).
#
# Build:   cvdp-pipeline/bench/sim-image/build.sh          (tags cvdp-sim:siliconcrew-v1)
FROM ubuntu:24.04@sha256:261d8cb462e9e7dba34577fd5e443220b1d9cc650157958bbab4523a5c5124e2
ARG DEBIAN_FRONTEND=noninteractive
ARG JOBS=4

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential git curl ca-certificates \
    python3 python3-dev python3-pip python3-venv \
    gperf flex bison autoconf automake libtool make perl help2man \
    libfl2 libfl-dev zlib1g zlib1g-dev \
    tcl-dev libreadline-dev libffi-dev pkg-config \
    && rm -rf /var/lib/apt/lists/*

COPY src/iverilog /tmp/iverilog
RUN cd /tmp/iverilog && sh autoconf.sh && \
    ./configure --prefix=/usr/local && make -j${JOBS} && make install && \
    rm -rf /tmp/iverilog

COPY src/yosys /tmp/yosys
# .git is excluded from the build context, so stamp the commits the way a release tarball would
# (yosys reads .gitcommit for its version string and to check the vendored ABC revision).
RUN cd /tmp/yosys && printf a1bb0255d > .gitcommit && printf 0cd90d0d2 > abc/.gitcommit && \
    make -j${JOBS} PREFIX=/usr/local ABCPULL=0 && \
    make install PREFIX=/usr/local ABCPULL=0 && rm -rf /tmp/yosys

COPY src/verilator /tmp/verilator
RUN cd /tmp/verilator && autoconf && \
    ./configure --prefix=/usr/local && make -j${JOBS} && make install && \
    rm -rf /tmp/verilator

RUN python3 -m venv /venv
ENV PATH=/venv/bin:$PATH
# Wheels are pre-downloaded by fetch_sources.sh into src/wheels; installs are offline and every
# lockfile entry is still checked against its sha256.
COPY requirements.lock.txt /tmp/requirements.lock.txt
COPY src/wheels /tmp/wheels
RUN pip install --no-cache-dir --no-index --find-links /tmp/wheels --require-hashes --no-deps \
        -r /tmp/requirements.lock.txt && \
    pip install --no-cache-dir --no-index --no-deps /tmp/wheels/cocotbext_pcie-*.whl && \
    rm -rf /tmp/wheels /tmp/requirements.lock.txt && \
    pip check

RUN mkdir -p /code /rundir/harness
WORKDIR /code
LABEL org.opencontainers.image.title="cvdp-sim (SiliconCrew pinned rebuild)" \
      org.opencontainers.image.description="Rebuild of nvidia/cvdp-sim:v1.0.0 recipe at pinned source SHAs"
