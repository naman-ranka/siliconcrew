# SiliconCrew formal-verification image.
#
# The base openroad/orfs image ships yosys but NO SMT solver, so SymbiYosys
# returns `DONE (ERROR, rc=16)` on every real proof. This layer adds solvers so sby can actually prove:
#   - z3      : reliable, used as `smtbmc z3`
#   - yices2  : best-effort; provides the default solver so a bare `smtbmc` engine works too
#
# Build (no build context needed):
#   python -m src.plugins build sby
# or, by hand from the repo root:
#   docker build -t siliconcrew-sby:latest - < plugins/sby/Dockerfile
FROM openroad/orfs:latest

USER root
ENV PATH="/OpenROAD-flow-scripts/tools/install/yosys/bin:${PATH}"

RUN apt-get update \
 && apt-get install -y --no-install-recommends z3 \
 && (apt-get install -y --no-install-recommends yices2 || echo "yices2 unavailable; z3 only") \
 && rm -rf /var/lib/apt/lists/*

# Newer openroad/orfs images ship yosys without `sby` itself.
# Install SymbiYosys when absent so `sby_tool` works out of the box.
RUN if ! command -v sby >/dev/null 2>&1; then \
      git clone --depth 1 https://github.com/YosysHQ/sby.git /tmp/sby \
      && make -C /tmp/sby PREFIX=/usr/local install \
      && rm -rf /tmp/sby; \
    fi

# They also dropped yosys-smtbmc, the front end sby proves with. It is three
# Python files from the Yosys source, taken at the version of the yosys here.
RUN if ! command -v yosys-smtbmc >/dev/null 2>&1; then \
      ver="v$(yosys -V | awk '{print $2}' | cut -d+ -f1)" \
      && git clone --depth 1 --branch "$ver" --no-recurse-submodules https://github.com/YosysHQ/yosys.git /tmp/yosys \
      && cp /tmp/yosys/backends/smt2/smtio.py /tmp/yosys/backends/smt2/ywio.py /usr/local/share/yosys/python3/ \
      && sed -e '1s|.*|#!/usr/bin/env python3|' \
           -e 's|@YOSYS_PROGRAM_PREFIX@||' \
           /tmp/yosys/backends/smt2/smtbmc.py > /usr/local/bin/yosys-smtbmc \
      && chmod +x /usr/local/bin/yosys-smtbmc \
      && rm -rf /tmp/yosys; \
    fi

# Fail the build if any piece of the formal/yosys stack is missing from PATH.
RUN yosys -V && yosys-smtbmc --help >/dev/null && sby --version && z3 --version
