# Copyright 2026 DataRobot, Inc. and its affiliates.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
# Copied from datarobot-user-models public_dropin_environments/python3_genai_agents/fips/; keep in sync.

"""Imported at every Python start in this image (sitecustomize on PYTHONPATH): halts the process when the FIPS
crypto module fails. See fips_guard.py next to this file.

DATAROBOT_FIPS_ENFORCE, the switch of the shell self-test wrappers: "false" turns the guard off even in FIPS mode,
"true" also halts when OpenSSL is not in FIPS mode (decision 22)."""

import os
import sys

import fips_guard

# Only in dr-environment, whose openssl.cnf patch rejects plain SHA-1.
import fips_uuid5  # noqa: F401

# Case and surrounding spaces are ignored, so "True" or " true " still enforce instead of failing open.
enforce = os.environ.get("DATAROBOT_FIPS_ENFORCE", "").strip().lower()

if enforce != "false" and fips_guard.fips_mode():
    # warn: nothing here does gRPC TLS. loggers=(): a root handler this early makes the app's logging.basicConfig()
    # a no-op. log_startup: children inherit the variable, so the entry point logs once and kernels, pip, uv stay
    # quiet; checks and the FATAL line still run everywhere.
    fips_guard.start(
        bundled_grpc="warn",
        loggers=(),
        log_startup=os.environ.get("DATAROBOT_FIPS_GUARD_LOGGED") != "1",
    )
    os.environ["DATAROBOT_FIPS_GUARD_LOGGED"] = "1"

    # Go binaries (pulumi, gh, task) have their own crypto. fips140=on runs Go's self-tests and puts crypto/tls in
    # FIPS settings; non-approved algorithms called directly still work (only fips140=only blocks them, best effort).
    # A preset only is kept, anything else becomes on. fips140ems=1 keeps TLS 1.2 Extended Master Secret enforced
    # (PRDSEC-3003: some Go 1.27 builds default it off).
    godebug = os.environ.get("GODEBUG", "").split(",")
    mode = "only" if "fips140=only" in godebug else "on"
    godebug = [kv for kv in godebug if kv and kv.split("=")[0] not in ("fips140", "fips140ems")]
    os.environ["GODEBUG"] = ",".join(godebug + [f"fips140={mode}", "fips140ems=1"])

    def _after_fork() -> None:
        # gunicorn replaces a worker that exits 78; 3 stops the whole pod.
        fips_guard.restart_watchdog(
            exit_code=3 if "gunicorn" in sys.modules else fips_guard.EXIT_CODE,
        )

    os.register_at_fork(after_in_child=_after_fork)
elif enforce == "true":
    fips_guard.halt("DATAROBOT_FIPS_ENFORCE=true but OpenSSL is not in FIPS mode")
