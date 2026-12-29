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

"""`uuid.uuid5` with its SHA-1 call marked as not used for security, as Python 3.14 does.

This image's OpenSSL config rejects a plain `hashlib.sha1`, which `uuid5` calls on older
Pythons. Importing this module replaces the function.
"""

import hashlib
import uuid


def uuid5(namespace: uuid.UUID, name: "str | bytes") -> uuid.UUID:
    """Return the version 5 UUID of `name` in `namespace`."""
    if isinstance(name, str):
        name = name.encode()
    digest = hashlib.sha1(namespace.bytes + name, usedforsecurity=False).digest()
    return uuid.UUID(bytes=digest[:16], version=5)


uuid.uuid5 = uuid5
