# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chad Peters · PXD2

import os as _os
import tempfile as _tf

_os.environ.setdefault("SQUAWK_STATE", _tf.mkdtemp(prefix="squawk-test-"))   # tests never touch the real sit-rep feed
