# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Settings for the required PostgreSQL tier of the fork gate."""

import os
from uuid import uuid4

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

from tests.settings import *  # noqa: F403

# The gate runner's throwaway test role also used by the lookup fork.
_RUNNER_DATABASE_URL = "postgresql://volkanos_test:volkanos_test@127.0.0.1:5432/enrichment_gate"
_url = os.environ.get("DATABASE_URL") or os.environ.get("ENRICHMENT_TEST_DATABASE_URL") or _RUNNER_DATABASE_URL
_database = dj_database_url.parse(_url, test_options={"NAME": f"test_enrichment_gate_{uuid4().hex}"})
if _database["ENGINE"] != "django.db.backends.postgresql":
    raise ImproperlyConfigured("The PostgreSQL tier requires a PostgreSQL database URL.")
DATABASES = {"default": _database}
