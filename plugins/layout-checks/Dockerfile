# Magic, Netgen and the process files run_drc / run_lvs check against.
#
# Everything is pinned: the tools by release tag, the process files by checksum.
# The known-findings list (known_drc.json) is only valid for these versions, so
# a version change here means running survey.py again and reading the diff.
#
# Build (no build context needed; downloads about 1.5 GB, keeps about 10 MB of it):
#   python -m src.plugins build layout-checks
# or, by hand from the repo root:
#   docker build -t siliconcrew-layout-checks:latest - < plugins/layout-checks/Dockerfile
FROM ubuntu:24.04 AS tools
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates git build-essential m4 tcsh python3 tcl-dev tk-dev libx11-dev \
 && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 --branch 8.3.623 https://github.com/RTimothyEdwards/magic.git /src/magic \
 && cd /src/magic && ./configure --prefix=/opt/eda --without-opengl >/dev/null \
 && make >/dev/null 2>&1 && make install >/dev/null 2>&1
RUN git clone --depth 1 --branch 1.5.316 https://github.com/RTimothyEdwards/netgen.git /src/netgen \
 && cd /src/netgen && ./configure --prefix=/opt/eda >/dev/null \
 && make >/dev/null 2>&1 && make install >/dev/null 2>&1

# Open PDKs 1.0.471, prebuilt by the litex-hub conda channel. Only the Magic and
# Netgen setup and the standard cells' SPICE are kept.
FROM ubuntu:24.04 AS pdk
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl lbzip2 \
 && rm -rf /var/lib/apt/lists/*
RUN mkdir -p /opt/pdk && cd /tmp \
 && fetch() { \
      curl -fsSL --retry 3 -o pdk.tar.bz2 "https://conda.anaconda.org/litex-hub/noarch/$1" \
      && echo "$2  pdk.tar.bz2" | sha256sum -c - \
      && shift 2 \
      && tar -I lbzip2 -xf pdk.tar.bz2 -C /opt/pdk --strip-components=2 --wildcards "$@" \
      && rm pdk.tar.bz2; \
    } \
 && fetch open_pdks.gf180mcuc-1.0.471_1_gd8bfd6f-20240223_100318.tar.bz2 \
      677c4d9b19543e8eacbc33c63f0d2e36191673acdb40fc4e0d09d532f83e1451 \
      'share/pdk/gf180mcuC/libs.tech/magic/*' \
      'share/pdk/gf180mcuC/libs.tech/netgen/*' \
      'share/pdk/gf180mcuC/libs.ref/gf180mcu_fd_sc_mcu7t5v0/spice/*' \
      'share/pdk/gf180mcuC/libs.ref/gf180mcu_fd_sc_mcu9t5v0/spice/*' \
 && fetch open_pdks.sky130a-1.0.471_0_g97d0844-20240223_100318.tar.bz2 \
      37736ab56036733eaaff5f8f77a42c98caf75c82bc6b5dae59a727d24eabdd83 \
      'share/pdk/sky130A/libs.tech/magic/*' \
      'share/pdk/sky130A/libs.tech/netgen/*' \
      'share/pdk/sky130A/libs.ref/sky130_fd_sc_hd/spice/*'

FROM ubuntu:24.04
RUN apt-get update \
 && apt-get install -y --no-install-recommends tcl tk m4 python3-minimal \
 && rm -rf /var/lib/apt/lists/*
COPY --from=tools /opt/eda /opt/eda
COPY --from=pdk /opt/pdk /opt/pdk
ENV PATH="/opt/eda/bin:${PATH}" PDK_ROOT=/opt/pdk

# Fail the build if a tool cannot load its process files.
RUN echo 'puts "tech [tech name] [drc list style]"; quit -noprompt' > /tmp/v.tcl \
 && for p in sky130A gf180mcuC; do \
      magic -dnull -noconsole -rcfile "/opt/pdk/$p/libs.tech/magic/$p.magicrc" /tmp/v.tcl </dev/null \
        | grep "^tech $p " || exit 1; \
      test -s "/opt/pdk/$p/libs.tech/netgen/${p}_setup.tcl" || exit 1; \
    done \
 && for l in sky130A/libs.ref/sky130_fd_sc_hd gf180mcuC/libs.ref/gf180mcu_fd_sc_mcu7t5v0 \
             gf180mcuC/libs.ref/gf180mcu_fd_sc_mcu9t5v0; do \
      test -s "/opt/pdk/$l/spice/$(basename $l).spice" || exit 1; \
    done \
 && echo 'puts "netgen ok"; quit' > /tmp/v.tcl && netgen -batch source /tmp/v.tcl | grep 'netgen ok' \
 && rm /tmp/v.tcl
